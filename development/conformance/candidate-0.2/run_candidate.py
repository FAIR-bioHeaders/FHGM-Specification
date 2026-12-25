# SPDX-License-Identifier: MPL-2.0
"""Independent runner for the FHGM 0.2 candidate lane (issues #48/#50/#51).

Evaluates candidate_manifest.json WITHOUT the checker under test. The layers
this runner owns and executes today are the ones an independent expectation can
be compared against before #49 integration:

    base       the pinned FHGFF3 2.0 candidate bytes (Specification PR #331,
               digest-verified on every run) over the header read by the
               toolkit's strict reader - this lane's own release, exactly as
               the sealed lane's base layer is v0.5.0 alone
    integrity  the file-bound SHA-512/256 recomputed over the covered bytes:
               verify or stale, the sealed semantics
    gff3       gff3-validate --no-header over the feature layer (required in
               full mode: an expected layer that silently skips is a failure)

The transport (K1) and model (selection/B1, K2-K6, fullModel) layers belong to
the #49 checker. Until its reviewed candidate interface lands, every entry
records them as NOT_RUN with an explicit blocked-prerequisite reason and the
clause-derived outcome the integration must reproduce (expectedWhenIntegrated);
this runner reports those states and never substitutes its own model verdict.

Fail-closed guarantees (issue #50):

* every one of the 92 sealed vectors appears exactly once as a carried entry;
  a missing, duplicated or empty suite refuses to run;
* sealed source bytes are verified against the sealed manifest's recorded
  digests before anything is derived (a sealed byte change fails this lane);
* every twin, control, history variant, chain step and ledger identity is
  RE-DERIVED from the sealed bytes on every run and compared with its recorded
  digest - a stale record anywhere is a failure;
* the candidate schema digest is pinned and verified;
* derivation guards (absent or contradictory ledger mappings, self-identity
  relinks, ambiguous pointer occurrences, real-taxon fabrication refusal,
  vacuous twins, invalid tamper inputs) are executed as self-tests on every
  run, in both modes;
* an expected layer outcome that cannot be observed (missing gff3 tool in full
  mode, unreadable header, unusable candidate bytes) fails instead of skipping.

Modes:
    python3 run_candidate.py --offline           # stdlib only: structure, sources,
                                                 # derivation, digests, guards
    python3 run_candidate.py --candidate-schema <pinned-2.0-bytes> \
        --gff3-validate <path>                   # adds base/integrity/gff3 observation
    python3 run_candidate.py ... --report-json <out> --verbose

Exit status: 0 when every recorded expectation matched, 1 on any mismatch,
2 when the suite itself cannot run.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
CONFORMANCE = HERE.parent
sys.path.insert(0, str(HERE))
from derive_candidate import (  # noqa: E402
    CONTROL_ACCESSION_NEW, CONTROL_ACCESSION_OLD, DerivationError, derive_candidate,
    recompute_checksum, sha256, stated_checksum, tamper_converted)
import integrate_checker  # noqa: E402

CANDIDATE_MANIFEST = HERE / "candidate_manifest.json"
LEDGER = HERE / "relink_ledger.json"
PROVENANCE = HERE / "provenance.json"
SEALED_MANIFEST = CONFORMANCE / "manifest.json"
SEALED_MATRIX = CONFORMANCE / "base_matrix.json"
REPORT_PATH = None


class Failure(Exception):
    """The candidate lane could not be run as recorded."""


def vector_path(rel):
    return (CONFORMANCE / rel).resolve()


def load_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise Failure(f"cannot read {path.name}: {error}")


def require_ledger_mapping(ledger_by_from, pointer):
    """The lookup every relink derivation goes through; absent mappings refuse."""
    entry = ledger_by_from.get(pointer)
    if entry is None:
        raise Failure(f"absent ledger mapping for predecessor checksum {pointer!r}: "
                      "an absent mapping must refuse, never guess")
    return entry


def validate_ledger(ledger):
    """Structural ledger checks: unique, non-contradictory, complete records."""
    problems = []
    entries = ledger.get("entries", [])
    if not entries:
        problems.append("the relink ledger is empty")
    froms = [e["mapping"]["from"] for e in entries]
    tos = [e["mapping"]["to"] for e in entries]
    if len(set(froms)) != len(froms):
        problems.append("ledger contradiction: one original checksum is mapped twice")
    if len(set(tos)) != len(tos):
        problems.append("ledger contradiction: two originals map to one converted checksum")
    for entry in entries:
        if not entry["original"].get("sha256") or not entry["original"].get("size") \
                or not entry["original"].get("statedChecksum"):
            problems.append(f"ledger entry {entry['predecessorFile']}: incomplete original "
                            "identity")
        if not entry["converted"].get("sha256") or not entry["converted"].get("size") \
                or not entry["converted"].get("checksum"):
            problems.append(f"ledger entry {entry['predecessorFile']}: incomplete converted "
                            "identity")
        if entry["mapping"]["from"] != entry["original"]["statedChecksum"]:
            problems.append(f"ledger entry {entry['predecessorFile']}: mapping source != the "
                            "original stated checksum")
        if entry["mapping"]["to"] != entry["converted"]["checksum"]:
            problems.append(f"ledger entry {entry['predecessorFile']}: mapping target != the "
                            "converted stated checksum")
    return problems


def verify_provenance(manifest):
    """The recorded provenance pins against this tree; every pin is required.

    Mirrors the sealed suite's discipline: a recorded artifact that changed
    under the manifest refuses the run. The runner verifies every pinned
    module except itself; tests/test_fhgm_candidate_conformance.py verifies
    the runner's own digest against the same record.
    """
    problems = []
    if not PROVENANCE.is_file():
        return [f"provenance record missing: {PROVENANCE.name}"]
    provenance = load_json(PROVENANCE)
    candidate = provenance.get("candidate", {})
    if candidate.get("sha256") != manifest["candidate"]["sha256"]:
        problems.append("provenance candidate digest != the candidate manifest pin")
    if candidate.get("commit") != manifest["candidate"]["commit"]:
        problems.append("provenance candidate commit != the candidate manifest pin")
    sealed_inputs = provenance.get("sealedInputs", {})
    for name, path in (("manifest", SEALED_MANIFEST), ("baseMatrix", SEALED_MATRIX)):
        record = sealed_inputs.get(name, {})
        actual = sha256(path.read_bytes())
        if record.get("sha256") != actual:
            problems.append(f"provenance sealedInputs.{name}: {actual} != recorded "
                            f"{record.get('sha256')} (stale provenance)")
        if record.get("size") != path.stat().st_size:
            problems.append(f"provenance sealedInputs.{name}: size moved")
    modules = provenance.get("laneModules", {})
    for name in ("derive_candidate.py", "make_candidate_manifest.py",
                 "integrate_checker.py", "integration_contract.json"):
        record = modules.get(name, {})
        path = HERE / name
        if not path.is_file():
            problems.append(f"provenance laneModules.{name}: module missing")
            continue
        actual = sha256(path.read_bytes())
        if record.get("sha256") != actual:
            problems.append(f"provenance laneModules.{name}: {actual} != recorded "
                            f"{record.get('sha256')} (re-record provenance.json after a "
                            "module change and rebuild the candidate manifest)")
    receipt = provenance.get("ncbiSyntheticConstructReceipt", {})
    if receipt.get("taxid") != 32630 or "synthetic construct" != receipt.get("scientificName"):
        problems.append("provenance NCBI synthetic-construct receipt is missing or states "
                        "another identifier than the derivation uses")
    return problems


def documented_map_from_manifest(manifest):
    """The recorded name->uri harvest, so offline runs need no YAML reader."""
    harvest = manifest["taxonomy"].get("documentedHarvest")
    if not isinstance(harvest, dict):
        raise Failure("candidate manifest records no documentedTaxonUris harvest")
    return {name: record["uri"] for name, record in harvest.items()}


def structural_problems(manifest, sealed):
    """Every structural claim of the candidate manifest against this tree."""
    problems = []
    carried = manifest["carried"]
    if not carried:
        problems.append("the candidate manifest carries no vectors: empty suite")
    ids = [entry["id"] for entry in carried]
    if len(set(ids)) != len(ids):
        problems.append("duplicate carried vector id in the candidate manifest")
    sealed_ids = [vector["id"] for vector in sealed["vectors"]]
    if sorted(ids) != sorted(sealed_ids):
        missing = sorted(set(sealed_ids) - set(ids))
        extra = sorted(set(ids) - set(sealed_ids))
        if missing:
            problems.append(f"carried entries missing for sealed vectors: {', '.join(missing)}")
        if extra:
            problems.append(f"carried entries for no sealed vector: {', '.join(extra)}")
    seen_controls = set()
    for control in manifest["controls"]:
        if control["id"] in seen_controls:
            problems.append(f"duplicate control id {control['id']}")
        seen_controls.add(control["id"])
    seen = set()
    for entry in manifest["history"]["variants"]:
        if entry["id"] in seen:
            problems.append(f"duplicate history variant id {entry['id']}")
        seen.add(entry["id"])
    cases = manifest["history"]["cases"]
    variants = manifest["history"]["variants"]
    if len(cases) != 8:
        problems.append(f"expected exactly eight history cases, recorded {len(cases)}")
    for case in cases:
        kinds = {v["kind"] for v in variants if v["case"] == case}
        if kinds != {"stale-pointer-converted-predecessor", "explicit-ledger-relinked"}:
            problems.append(f"history case {case}: missing a variant kind (has {sorted(kinds)})")
    # source digests against the sealed manifest records
    sealed_by_id = {vector["id"]: vector for vector in sealed["vectors"]}
    for entry in carried:
        source = sealed_by_id.get(entry["id"])
        if source is None:
            continue
        for field in ("sha256", "size", "statedChecksum"):
            recorded = entry["source"].get(field)
            wanted = {"sha256": source["bytes"]["sha256"], "size": source["bytes"]["size"],
                      "statedChecksum": source["checksum"]}[field]
            if recorded != wanted:
                problems.append(f"{entry['id']}: source record {field} {recorded!r} != sealed "
                                f"manifest {wanted!r}")
        if entry["sealedExpectation"]["expected"] != source["expected"]:
            problems.append(f"{entry['id']}: sealed polarity changed under the candidate lane")
    return problems


def verify_sources(carried):
    """The sealed bytes on disk are the bytes the sealed manifest records."""
    problems = []
    for entry in carried:
        path = vector_path(entry["source"]["file"])
        if not path.is_file():
            problems.append(f"{entry['id']}: sealed source file missing: {entry['source']['file']}")
            continue
        data = path.read_bytes()
        if sha256(data) != entry["source"]["sha256"]:
            problems.append(f"{entry['id']}: sealed source bytes changed (sha256 "
                            f"{sha256(data)} != recorded {entry['source']['sha256']}); this lane "
                            "never evaluates moved sealed fixtures")
        elif stated_checksum(data) != entry["source"]["statedChecksum"]:
            problems.append(f"{entry['id']}: sealed source stated checksum moved")
    return problems


def rebuild_cases(manifest, sealed, ledger):
    """Re-derive every case's bytes from the sealed sources; compare records.

    Returns (cases, problems). Each case: {id, kind, bytes, twin record,
    expected layers, predecessors (recorded identities), modelState}.
    """
    problems = []
    sealed_by_id = {vector["id"]: vector for vector in sealed["vectors"]}
    sealed_by_file = {}
    for vector in sealed["vectors"]:
        sealed_by_file.setdefault(vector["file"], vector)
    documented = documented_map_from_manifest(manifest)
    ledger_by_from = {entry["mapping"]["from"]: entry for entry in ledger["entries"]}

    def derive(sealed_vector, **kwargs):
        data = vector_path(sealed_vector["file"]).read_bytes()
        return derive_candidate(data, checksum_outcome=sealed_vector["layers"]["checksum"],
                                documented_taxon_uris=documented, **kwargs)

    def compare(case_id, derived, recorded, label):
        actual = {"size": len(derived), "sha256": sha256(derived),
                  "checksum": stated_checksum(derived)}
        for field in ("size", "sha256", "checksum"):
            if actual[field] != recorded.get(field):
                problems.append(f"{case_id}: re-derived {label} {field} {actual[field]!r} != "
                                f"recorded {recorded.get(field)!r} (stale record or moved source)")
        return actual

    cases = []
    twins = {}
    # --- carried: all 92 ------------------------------------------------------
    for entry in manifest["carried"]:
        sealed_vector = sealed_by_id[entry["id"]]
        derived, method, _ = derive(sealed_vector,
                                    keep_citation=entry["derivation"]["keepCitation"])
        if method != entry["derivation"]["method"]:
            problems.append(f"{entry['id']}: re-derived method {method!r} != recorded "
                            f"{entry['derivation']['method']!r}")
        compare(entry["id"], derived, entry["twin"], "twin")
        twins[entry["id"]] = derived
        cases.append({
            "id": entry["id"], "kind": "carried", "bytes": derived,
            "expected": entry["layers"], "entry": entry,
            "predecessors": entry.get("context", {}).get("predecessors", []),
        })
    # --- ledger consistency against the re-derived twins ----------------------
    for ledger_entry in ledger["entries"]:
        users = ledger_entry["predecessorVectors"]
        source_vector = sealed_by_file.get(ledger_entry["predecessorFile"])
        if source_vector is None:
            problems.append(f"ledger: no sealed vector for {ledger_entry['predecessorFile']}")
            continue
        converted = twins.get(source_vector["id"])
        if converted is None:
            problems.append(f"ledger: {source_vector['id']} was not carried")
            continue
        compare(f"ledger[{ledger_entry['predecessorFile']}]", converted,
                ledger_entry["converted"], "converted predecessor")
        original = vector_path(source_vector["file"]).read_bytes()
        if sha256(original) != ledger_entry["original"]["sha256"]:
            problems.append(f"ledger: original bytes of {ledger_entry['predecessorFile']} moved")
        if stated_checksum(original) != ledger_entry["mapping"]["from"]:
            problems.append(f"ledger: original stated checksum of "
                            f"{ledger_entry['predecessorFile']} moved")
        for user in users:
            if user not in sealed_by_id:
                problems.append(f"ledger: {user} is not a sealed vector")
    # --- controls -------------------------------------------------------------
    control_derivations = {
        "control-missing-taxon-uri": lambda: derive(sealed_by_id["both-reference-forms"],
                                                    add_taxon_uri=False),
        "control-invalid-taxon-uri": lambda: derive(
            sealed_by_id["both-reference-forms"],
            taxon_uri_override=manifest["taxonomy"].get("controlValue", {}).get(
                "uri", "https://example.invalid/taxonomy:0000")),
    }
    for control in manifest["controls"]:
        factory = control_derivations.get(control["id"])
        if factory is None:
            problems.append(f"control {control['id']}: the runner has no derivation for it")
            continue
        derived, _, _ = factory()
        compare(control["id"], derived, control["carrier"], "control")
        cases.append({"id": control["id"], "kind": "control", "bytes": derived,
                      "expected": control["layers"], "entry": control, "predecessors": []})
    # --- history variants ------------------------------------------------------
    for variant in manifest["history"]["variants"]:
        case_id = variant["case"]
        sealed_vector = sealed_by_id[case_id]
        if variant["kind"] == "stale-pointer-converted-predecessor":
            derived = twins[case_id]
        elif variant["kind"] == "explicit-ledger-relinked":
            relinks = [require_ledger_mapping(ledger_by_from, mapping["from"])["mapping"]
                       for mapping in variant["relinks"]]
            derived, _, _ = derive(sealed_vector, relinks=relinks)
        else:
            problems.append(f"{variant['id']}: unknown history variant kind "
                            f"{variant['kind']!r}")
            continue
        compare(variant["id"], derived, variant["carrier"], "history carrier")
        cases.append({"id": variant["id"], "kind": "history-variant", "bytes": derived,
                      "expected": variant["layers"], "entry": variant,
                      "predecessors": variant["predecessors"]})
    # --- three-snapshot chain, oldest-first ------------------------------------
    chain = manifest["history"]["chain"]
    b_successor = sealed_by_id["opaque-version-b-successor"]
    a_reused = sealed_by_id["opaque-version-a-reused"]
    step_a = twins["opaque-version-a-initial"]
    compare("chain-step-1", step_a, chain["steps"][0]["identity"], "chain step 1")
    step_b, _, _ = derive(b_successor, relinks=[{"from": chain["steps"][1]["relink"]["from"],
                                                 "to": chain["steps"][1]["relink"]["to"]}])
    if chain["steps"][1]["relink"]["to"] != stated_checksum(step_a):
        problems.append("chain step 2 does not relink to step 1's verified identity")
    compare("chain-step-2", step_b, chain["steps"][1]["identity"], "chain step 2")
    if stated_checksum(step_b) != stated_checksum(step_b) or \
            recompute_checksum(step_b) != stated_checksum(step_b):
        problems.append("chain step 2 identity does not cover its own bytes")
    step_c, _, _ = derive(a_reused, relinks=[{"from": chain["steps"][2]["relink"]["from"],
                                              "to": chain["steps"][2]["relink"]["to"]}])
    if chain["steps"][2]["relink"]["to"] != stated_checksum(step_b):
        problems.append("chain step 3 does not relink to step 2's RELINKED identity")
    compare("chain-step-3", step_c, chain["steps"][2]["identity"], "chain step 3")
    if recompute_checksum(step_c) != stated_checksum(step_c):
        problems.append("chain step 3 identity does not cover its own bytes")
    chain_bytes = {"opaque-chain-step-b-relinked": step_b, "opaque-chain-step-c-relinked": step_c}
    for check in chain["checks"]:
        derived = chain_bytes.get(check["id"])
        if derived is None:
            problems.append(f"chain check {check['id']}: no re-derived bytes")
            continue
        compare(check["id"], derived, check["carrier"], "chain carrier")
        cases.append({"id": check["id"], "kind": "chain-check", "bytes": derived,
                      "expected": check["layers"], "entry": check,
                      "predecessors": check["predecessors"]})
    # --- additional history controls -------------------------------------------
    snap_v1_vector = sealed_by_file["../examples/model/snapshot-v1.fhgff3.gff3"]
    snap_v1_twin = twins[snap_v1_vector["id"]]
    for additional in manifest["history"]["additionalControls"]:
        if additional["kind"] == "tampered-predecessor-blocked-prerequisite":
            tampered = tamper_converted(snap_v1_twin)
            predecessor_record = additional["predecessors"][0]
            actual = {"size": len(tampered), "sha256": sha256(tampered),
                      "checksum": stated_checksum(tampered)}
            for field, value in actual.items():
                if predecessor_record.get(field) != value:
                    problems.append(f"{additional['id']}: re-derived tampered predecessor "
                                    f"{field} {value!r} != recorded {predecessor_record.get(field)!r}")
            if recompute_checksum(tampered) == stated_checksum(tampered):
                problems.append(f"{additional['id']}: the tamper control's checksum verifies; "
                                "the control is vacuous")
            # the carrier is the -relinked twin of its case
            relinked_id = f"{additional['case']}-relinked"
            relinked = next((c for c in cases if c["id"] == relinked_id), None)
            if relinked is None:
                problems.append(f"{additional['id']}: missing its relinked carrier {relinked_id}")
            else:
                compare(additional["id"], relinked["bytes"], additional["carrier"],
                        "tamper-case carrier")
                cases.append({"id": additional["id"], "kind": "history-control",
                              "bytes": relinked["bytes"], "expected": additional["layers"],
                              "entry": additional,
                              "predecessors": additional["predecessors"],
                              "predecessorBytes": {"tampered": tampered}})
        elif additional["kind"] == "wrong-assembly-under-converted-history":
            pred, _, _ = derive(snap_v1_vector, replacements=[
                (CONTROL_ACCESSION_OLD, CONTROL_ACCESSION_NEW, 2)])
            compare(additional["id"] + "-predecessor", pred, additional["predecessors"][0],
                    "wrong-assembly control predecessor")
            if recompute_checksum(pred) != stated_checksum(pred):
                problems.append(f"{additional['id']}: the wrong-assembly predecessor's stated "
                                "checksum does not cover its bytes")
            carrier, _, _ = derive(sealed_by_id[additional["case"]], relinks=[{
                "from": stated_checksum(vector_path(snap_v1_vector["file"]).read_bytes()),
                "to": stated_checksum(pred)}])
            compare(additional["id"], carrier, additional["carrier"], "wrong-assembly carrier")
            cases.append({"id": additional["id"], "kind": "history-control", "bytes": carrier,
                          "expected": additional["layers"], "entry": additional,
                          "predecessors": additional["predecessors"],
                          "predecessorBytes": {"wrongAssembly": pred}})
        else:
            problems.append(f"{additional['id']}: unknown additional control kind "
                            f"{additional['kind']!r}")
    # --- predecessor supplies: resolve every recorded predecessor identity to
    # actual bytes from the pool of sealed originals and derived artifacts, so
    # the integration adapter can hand the checker the exact recorded history.
    # Lookup is by recorded sha256: a supply that matches no artifact, or whose
    # stated checksum disagrees with its bytes, is a failure, never a guess.
    pool = {}
    for vector in sealed["vectors"]:
        data = vector_path(vector["file"]).read_bytes()
        pool[sha256(data)] = data
    for twin in twins.values():
        pool.setdefault(sha256(twin), twin)
    for case in cases:
        pool.setdefault(sha256(case["bytes"]), case["bytes"])
        for extra in (case.get("predecessorBytes") or {}).values():
            pool.setdefault(sha256(extra), extra)
    for case in cases:
        supplies = []
        for record in case.get("predecessors") or []:
            recorded_sha = record.get("sha256")
            recorded_stated = record.get("statedChecksum") or record.get("checksum")
            data = pool.get(recorded_sha)
            if data is None:
                problems.append(f"{case['id']}: predecessor supply "
                                f"{record.get('file', record.get('supply', '?'))} sha256 "
                                f"{recorded_sha!r} matches no sealed or derived artifact")
                continue
            if stated_checksum(data) != recorded_stated:
                problems.append(f"{case['id']}: predecessor supply {recorded_sha[:16]}... states "
                                f"{stated_checksum(data)!r}, recorded {recorded_stated!r}")
                continue
            supplies.append({"label": record.get("supply"), "file": record.get("file"),
                             "sha256": recorded_sha, "statedChecksum": recorded_stated,
                             "bytes": data})
        if len(supplies) != len(case.get("predecessors") or []):
            problems.append(f"{case['id']}: only {len(supplies)} of "
                            f"{len(case.get('predecessors') or [])} predecessor supplies resolved")
        case["predecessorSupplies"] = supplies
    return cases, problems


# --- guards -------------------------------------------------------------------

def run_guards(manifest, sealed, ledger):
    """Execute the recorded derivation guards as negative self-tests."""
    problems = []
    sealed_by_id = {vector["id"]: vector for vector in sealed["vectors"]}
    documented = documented_map_from_manifest(manifest)
    base_vector = sealed_by_id["both-reference-forms"]
    base_data = vector_path(base_vector["file"]).read_bytes()

    def expect_guard(guard_id, action, wanted):
        try:
            action()
        except (DerivationError, Failure) as error:
            if wanted not in str(error):
                problems.append(f"guard {guard_id}: error {str(error)!r} does not contain "
                                f"{wanted!r}")
            return
        problems.append(f"guard {guard_id}: no refusal raised (expected {wanted!r})")

    for guard in manifest["history"]["guards"]:
        gid, wanted = guard["id"], guard["expectedError"]
        if gid == "guard-absent-ledger-mapping":
            ledger_by_from = {e["mapping"]["from"]: e for e in ledger["entries"]}
            expect_guard(gid, lambda: require_ledger_mapping(
                ledger_by_from, "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="), wanted)
        elif gid == "guard-contradictory-ledger":
            broken = json.loads(json.dumps(ledger))
            broken["entries"].append(dict(broken["entries"][0]))
            found = validate_ledger(broken)
            if not any(wanted in problem for problem in found):
                problems.append(f"guard {gid}: contradictory ledger not refused ({found})")
        elif gid == "guard-self-identity-relink":
            own = stated_checksum(base_data)
            expect_guard(gid, lambda: derive_candidate(
                base_data, checksum_outcome="verify", documented_taxon_uris=documented,
                relinks=[{"from": own, "to": own}]), wanted)
        elif gid == "guard-ambiguous-pointer-occurrence":
            expect_guard(gid, lambda: derive_candidate(
                base_data, checksum_outcome="verify", documented_taxon_uris=documented,
                relinks=[{"from": "BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB=",
                          "to": "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="}]),
                wanted)
        elif gid == "guard-real-taxon-no-fabrication":
            real = sealed_by_id["noncoding-root-gene"]
            real_data = vector_path(real["file"]).read_bytes()
            expect_guard(gid, lambda: derive_candidate(
                real_data, checksum_outcome="verify", documented_taxon_uris={}), wanted)
        elif gid == "guard-reconversion-refused":
            once, _, _ = derive_candidate(base_data, checksum_outcome="verify",
                                          documented_taxon_uris=documented)
            expect_guard(gid, lambda: derive_candidate(
                once, checksum_outcome="verify", documented_taxon_uris=documented), wanted)
        elif gid == "guard-tamper-requires-valid-conversion":
            once, _, _ = derive_candidate(base_data, checksum_outcome="verify",
                                          documented_taxon_uris=documented)
            tampered = tamper_converted(once)
            expect_guard(gid, lambda: tamper_converted(tampered), wanted)
        else:
            problems.append(f"guard {gid}: the runner has no self-test for it")
    return problems


# --- observed layers -----------------------------------------------------------

class CandidateLanes:
    """The independent base layer over the pinned candidate bytes, plus gff3."""

    def __init__(self, candidate_bytes, gff3_tool):
        import jsonschema
        self.validator = jsonschema.Draft202012Validator(
            json.loads(candidate_bytes),
            format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER)
        self.gff3_tool = gff3_tool

    def base(self, data):
        from bioheaders import HEADER, header_text, load_yaml, sequence_parts
        try:
            header = load_yaml("\n".join(
                header_text(line, b"#~")
                for kind, line in sequence_parts([data], b"#~", gff3=True)
                if kind is HEADER))
        except Exception as error:  # noqa: BLE001 - any reader refusal is a base reject
            return "reject", f"header unreadable by the strict reader: {error}"
        errors = sorted(self.validator.iter_errors(header), key=str)
        if not errors:
            return "accept", ""
        text = " | ".join(
            f"{'/'.join(str(part) for part in error.absolute_path)}: {error.message}"
            for error in errors)
        return "reject", text

    def gff3(self, data):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "case.fhgff3.gff3"
            path.write_bytes(data)
            result = subprocess.run([self.gff3_tool, "--no-header", str(path)],
                                    capture_output=True, text=True)
        return ("accept" if result.returncode == 0 else "reject"), \
            (result.stdout + result.stderr).strip()


def reasons_contain(text, expected):
    wanted = expected if isinstance(expected, list) else [expected]
    def normalise(value):
        return value.replace("'", '"').replace("\\\\", "\\")
    haystack = normalise(text)
    return all(normalise(part) in haystack for part in wanted)


def observe_case(case, lanes):
    """Observe the three owned layers of one case; return problems + actuals."""
    problems = []
    expected = case["expected"]
    data = case["bytes"]

    base_expect = expected["base"]["expect"]
    base_actual, base_text = lanes.base(data)
    if base_actual != base_expect:
        problems.append(f"base layer {base_actual} != expected {base_expect}: {base_text[:400]}")
    elif base_actual == "reject":
        wanted = expected["base"].get("reasonContains")
        if wanted and not reasons_contain(base_text, wanted):
            problems.append(f"base reject text lacks {wanted!r}: {base_text[:400]}")

    integrity_expect = expected["integrity"].split(" ")[0]
    stated = stated_checksum(data)
    recomputed = recompute_checksum(data)
    integrity_actual = "verify" if recomputed == stated else "stale"
    if integrity_actual != integrity_expect:
        problems.append(f"integrity {integrity_actual} != expected {integrity_expect} "
                        f"(stated {stated}, recomputed {recomputed})")

    gff3_expect = expected["gff3"].split(" ")[0]
    gff3_actual, gff3_text = lanes.gff3(data)
    if gff3_actual != gff3_expect:
        problems.append(f"gff3 layer {gff3_actual} != expected {gff3_expect}: {gff3_text[:300]}")

    # Predecessor-side integrity expectations (tamper control).
    for label, pred_bytes in (case.get("predecessorBytes") or {}).items():
        pred_expect = "stale" if label == "tampered" else "verify"
        pred_actual = ("verify" if recompute_checksum(pred_bytes) == stated_checksum(pred_bytes)
                       else "stale")
        if pred_actual != pred_expect:
            problems.append(f"{label} predecessor integrity {pred_actual} != expected "
                            f"{pred_expect}")

    return problems, {"base": base_actual, "integrity": integrity_actual, "gff3": gff3_actual,
                      "baseText": base_text[:400], "modelState": "NOT_RUN (blocked-prerequisite: "
                      "candidate base not registrable in the 0.1 checker; awaiting the reviewed "
                      "#49 interface)"}


def integrated_expectation(entry, candidate_sha256):
    """Normalize one manifest entry's expectedWhenIntegrated for the adapter."""
    expected_when = entry.get("expectedWhenIntegrated") or {}
    if not expected_when.get("model"):
        raise Failure(f"{entry.get('id')}: no clause-derived integrated model expectation "
                      "recorded; the integrated lane refuses cases without one")
    expectation = {"model": expected_when["model"]}
    reason = expected_when.get("reasonContains") or expected_when.get("reason")
    if reason:
        expectation["reasonContains"] = reason
    if "candidate 2.0 bytes selected" in (expected_when.get("selection") or ""):
        expectation["selectionContains"] = candidate_sha256[:16]
    return expectation


def registered_base_problems(base_paths):
    """Every supplied base must be a registered released base of the 0.1 registry."""
    registry_path = CONFORMANCE.parent / "model" / "base-schemas.json"
    registry = json.loads(registry_path.read_text())
    registered = {record["sha256"]: record for record in registry["bases"]}
    problems = []
    for path in base_paths:
        if not path.is_file():
            problems.append(f"--base-schema {path}: no such file")
            continue
        digest = sha256(path.read_bytes())
        if digest not in registered:
            problems.append(f"--base-schema {path} (sha256 {digest[:16]}...) is not a "
                            "registered released FHGFF3 base")
    return problems


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--candidate-schema", type=Path,
                        help="the pinned FHGFF3 2.0 candidate bytes (required unless --offline)")
    parser.add_argument("--gff3-validate", default=os.environ.get("GFF3_VALIDATE"),
                        help="gff3-validate executable (required in full mode: an expected "
                             "layer must never silently skip)")
    parser.add_argument("--integrate-checker", type=Path,
                        help="path to the reviewed #49 candidate-aware checker; switches the "
                             "transport/model layers from NOT_RUN blocked-prerequisite to "
                             "observed and compares them with the clause-derived "
                             "expectedWhenIntegrated outcomes")
    parser.add_argument("--integration-contract", type=Path,
                        help="integration contract (default: integration_contract.json beside "
                             "this runner)")
    parser.add_argument("--base-schema", type=Path, action="append", default=[],
                        help="registered released FHGFF3 bases for the integrated lane "
                             "(v0.5.0 and v0.6.0), so unchanged 1.1/1.2 predecessors are "
                             "judged by their own cited bytes")
    parser.add_argument("--offline", action="store_true",
                        help="structure, sources, derivations, digests and guards only "
                             "(standard library)")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--report-json", type=Path)
    args = parser.parse_args()
    global REPORT_PATH
    REPORT_PATH = args.report_json

    manifest = load_json(CANDIDATE_MANIFEST)
    ledger = load_json(LEDGER)
    sealed = load_json(SEALED_MANIFEST)

    problems = verify_provenance(manifest)
    for source_name, path in (("manifest", SEALED_MANIFEST), ("baseMatrix", SEALED_MATRIX)):
        recorded = manifest["sources"][source_name]["sha256"]
        actual = sha256(path.read_bytes())
        if recorded != actual:
            problems.append(f"candidate manifest sources.{source_name}: sealed bytes {actual} "
                            f"!= recorded {recorded} (stale candidate manifest)")

    problems += validate_ledger(ledger)
    problems += structural_problems(manifest, sealed)
    problems += verify_sources(manifest["carried"])
    if problems:
        for problem in problems:
            print(f"record: {problem}")
        raise Failure("the recorded candidate suite does not match this tree")

    cases, rebuild_problems = rebuild_cases(manifest, sealed, ledger)
    guard_problems = run_guards(manifest, sealed, ledger)
    problems = rebuild_problems + guard_problems
    if problems:
        for problem in problems:
            print(f"FAIL {problem}")
        raise Failure("re-derivation or guard self-tests disagree with the recorded suite")
    print(f"Derivation: {len(cases)} cases re-derived from the sealed bytes; every recorded "
          f"digest matched; {len(manifest['history']['guards'])} derivation guards refused as "
          "recorded.")

    if args.offline:
        print("Offline lane: structure, sources, derivations, digests, ledger and guards "
              "verified (standard library only; base/integrity/gff3 layers not run).")
        summary = {"mode": "offline", "cases": len(cases), "carried": len(manifest['carried']),
                   "controls": len(manifest['controls']),
                   "historyVariants": len(manifest['history']['variants']),
                   "chainChecks": len(manifest['history']['chain']['checks']),
                   "historyControls": len(manifest['history']['additionalControls']),
                   "guards": len(manifest['history']['guards']),
                   "modelLayer": "NOT_RUN (blocked prerequisite, awaiting #49)"}
        if args.report_json:
            args.report_json.write_text(json.dumps(
                {"evidenceVersion": 1, "status": "completed-offline", "summary": summary},
                indent=2) + "\n")
        return 0

    # --- full mode -------------------------------------------------------------
    candidate_pin = manifest["candidate"]["sha256"]
    if args.candidate_schema is None:
        raise Failure("full mode requires --candidate-schema with the pinned FHGFF3 2.0 "
                      "candidate bytes")
    candidate_bytes = args.candidate_schema.read_bytes()
    actual_digest = sha256(candidate_bytes)
    if actual_digest != candidate_pin:
        raise Failure(f"candidate schema digest {actual_digest} != pinned {candidate_pin}: "
                      "refusing to evaluate against unknown bytes (no fallback)")
    gff3_tool = args.gff3_validate or shutil.which("gff3-validate")
    if not gff3_tool:
        raise Failure("full mode requires gff3-validate: the recorded gff3 expectations must "
                      "be observed, not skipped")
    lanes = CandidateLanes(candidate_bytes, gff3_tool)
    print(f"Candidate base pinned: {manifest['candidate']['source']} @ "
          f"{manifest['candidate']['commit'][:8]} (sha256 {actual_digest[:16]}...) - "
          "draft candidate, registers nothing")

    failed = []
    results = []
    for case in cases:
        case_problems, actual = observe_case(case, lanes)
        results.append({"id": case["id"], "kind": case["kind"],
                        "expected": {k: case["expected"][k] for k in ("base", "integrity", "gff3")},
                        "actual": actual, "matched": not case_problems})
        if case_problems:
            failed.append(case["id"])
            print(f"FAIL {case['id']}")
            for problem in case_problems:
                print(f"     {problem}")
        elif args.verbose:
            print(f"ok[{case['kind']:>15}] {case['id']:<52} base={actual['base']} "
                  f"integrity={actual['integrity']} gff3={actual['gff3']}")

    counts = {
        "casesVisited": len(results),
        "carried": sum(1 for r in results if r["kind"] == "carried"),
        "controls": sum(1 for r in results if r["kind"] == "control"),
        "historyVariants": sum(1 for r in results if r["kind"] == "history-variant"),
        "chainChecks": sum(1 for r in results if r["kind"] == "chain-check"),
        "historyControls": sum(1 for r in results if r["kind"] == "history-control"),
        "baseAccepts": sum(1 for r in results if r["actual"]["base"] == "accept"),
        "baseRejects": sum(1 for r in results if r["actual"]["base"] == "reject"),
        "integrityVerify": sum(1 for r in results if r["actual"]["integrity"] == "verify"),
        "integrityStale": sum(1 for r in results if r["actual"]["integrity"] == "stale"),
        "gff3Accepts": sum(1 for r in results if r["actual"]["gff3"] == "accept"),
        "gff3Rejects": sum(1 for r in results if r["actual"]["gff3"] == "reject"),
        "modelLayer": "NOT_RUN for every case (blocked prerequisite: the reviewed #49 "
                      "candidate interface has not landed; expectedWhenIntegrated records the "
                      "clause-derived outcomes)",
        "guardsExecuted": len(manifest["history"]["guards"]),
    }
    print("\nCandidate-lane counts: " + "; ".join(f"{k}={v}" for k, v in counts.items()
                                                  if k != "modelLayer"))

    integrated_section = None
    if args.integrate_checker is None:
        print(f"model/transport layers: {counts['modelLayer']}")
    if args.integrate_checker is not None:
        if args.base_schema == []:
            raise Failure("--integrate-checker requires --base-schema for both registered "
                          "released bases (mixed-carrier predecessors are judged by their "
                          "own cited bytes)")
        base_problems = registered_base_problems(args.base_schema)
        if base_problems:
            for problem in base_problems:
                print(f"FAIL {problem}")
            raise Failure("the integrated lane refuses unregistered base bytes")
        contract = integrate_checker.load_contract(args.integration_contract)
        integrated_cases = []
        for case in cases:
            integrated_case = dict(case)
            integrated_case["integratedExpectation"] = integrated_expectation(
                case["entry"], candidate_pin)
            integrated_cases.append(integrated_case)
        results_i, problems_i, identity = integrate_checker.run_integrated_cases(
            integrated_cases, args.integrate_checker, contract, args.base_schema,
            args.candidate_schema)
        integrated_section = {
            "identity": identity,
            "contract": contract.get("pinnedCheckerRevision") or contract.get("status"),
            "cases": results_i,
            "counts": {
                "integratedVisited": len(results_i),
                "modelPasses": sum(1 for r in results_i if r["actual"]["model"] == "pass"),
                "modelRejects": sum(1 for r in results_i if r["actual"]["model"] == "reject"),
                "modelNotRun": sum(1 for r in results_i if r["actual"]["model"] == "not-run"),
                "refusals": sum(1 for r in results_i if r["actual"]["model"] == "refused"),
                "parityMismatches": sum(1 for r in results_i if not r["matched"]),
            },
        }
        counts["modelLayer"] = ("OBSERVED through the reviewed #49 checker "
                                f"(sha256 {identity['checkerSha256'][:16]}...): "
                                + "; ".join(f"{k}={v}" for k, v in
                                            integrated_section["counts"].items()))
        print(f"Integrated transport/model layers: {counts['modelLayer']}")
        for problem in problems_i:
            print(f"FAIL integrated: {problem}")
        failed.extend(sorted({problem.split(':')[0] for problem in problems_i}))

    if args.report_json:
        args.report_json.write_text(json.dumps(
            {"evidenceVersion": 1, "status": "mismatch" if failed else "completed",
             "candidate": manifest["candidate"], "counts": counts, "cases": results,
             "integrated": integrated_section},
            indent=2) + "\n")
    if failed:
        print(f"\nFAILED {len(failed)} of {len(results)} cases: {', '.join(failed)}")
        return 1
    print(f"\nOK: {len(results)} candidate-lane cases matched their clause-derived "
          "expectations on the owned layers (base, integrity, gff3); transport/model layers "
          "remain NOT_RUN blocked-prerequisite pending #49.")
    return 0


def entrypoint():
    """The process wrapper: every refusal becomes the recorded report and exit 2."""
    try:
        raise SystemExit(main())
    except (Failure, DerivationError, OSError, json.JSONDecodeError) as failure:
        if REPORT_PATH is not None:
            REPORT_PATH.write_text(json.dumps({"evidenceVersion": 1, "status": "refused",
                                               "reason": str(failure)}, indent=2) + "\n")
        print(f"run_candidate: {failure}", file=sys.stderr)
        raise SystemExit(2)


if __name__ == "__main__":
    entrypoint()
