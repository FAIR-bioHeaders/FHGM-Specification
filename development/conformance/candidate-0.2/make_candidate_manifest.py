# SPDX-License-Identifier: MPL-2.0
"""Build candidate_manifest.json and relink_ledger.json for the FHGM 0.2 lane.

    python3 make_candidate_manifest.py            # (re)build both records
    python3 make_candidate_manifest.py --check    # rebuild in memory, compare to committed

Every expectation below is clause-derived BEFORE any run: from the pinned
FHGFF3 2.0 schema bytes (Specification v1.0.0), the sealed manifest's
own recorded expectations, the published K1-K6 rule text and the #48 history
policy ("a 2.0 successor may cite an unchanged older predecessor subject to
exact identity and existing K6 checks; never silently rewrite a pointer;
explicit relinking needs a verified ledger"). Nothing is read from the checker
under test. Twin digests are mechanical consequences of the deterministic
derivation in derive_candidate.py; the runner re-derives and compares them on
every run, so a sealed byte change anywhere fails the lane.

Accounting (issue #50): every one of the 92 sealed vectors appears exactly once
as a carried entry with applicability, source digest, derivation, twin digest,
expected layers and expected-when-integrated outcomes. The eight positive
history cases additionally gain -stale-converted and -relinked variants
(issue #51), plus the three-snapshot relinked chain, the tampered-predecessor
blocked-prerequisite control, the wrong-assembly converted control, the two
taxonomy controls and the derivation-guard self-tests.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from derive_candidate import (  # noqa: E402
    CANDIDATE_CITATION, CONTROL_ACCESSION_NEW, CONTROL_ACCESSION_OLD, SYNTHETIC_TAXON_URI,
    DerivationError, derive_candidate, sha256, stated_checksum, tamper_converted)

HERE = Path(__file__).resolve().parent
CONFORMANCE = HERE.parent
MANIFEST = CONFORMANCE / "manifest.json"
MATRIX = CONFORMANCE / "base_matrix.json"
OUT_MANIFEST = HERE / "candidate_manifest.json"
OUT_LEDGER = HERE / "relink_ledger.json"

CANDIDATE_PROVENANCE = {
    "source": "FAIR-bioHeaders/FAIR-bioHeaders-Specification v1.0.0",
    "commit": "fde0e6d01aa6ff564f33e1c07f84d587a2950af9",
    "tag": "v1.0.0",
    "path": "fhgff3.json",
    "sha256": "976d195f302dc9acaf86335106a58681c699afd6aa7b0528ce64b2f6f1a7a052",
    "gitBlob": "de3523a0c6bf047c9c78d699dc3175eca12da851",
    "id": CANDIDATE_CITATION,
    "schemaVersion": "2.0",
    "status": "Released FHGFF3 2.0 carrier, identical to the #331 candidate pin. "
              "FHGM 0.2 remains opt-in development evidence only.",
}

# Vectors whose defect is at a prerequisite layer (base selection, base validation,
# integrity, or a failing predecessor) rather than an earned K-rule on the carrier.
# These yield fullModel "not-run" (blocked) in the 0.2 checker, not "reject" (earned).
# Independently justified: verified from the sealed vector files and the checker's
# own receipt semantics (a prerequisite failure blocks the carrier's model verdict).
PREREQUISITE_FAILURE_IDS = {
    "carrier-cites-raw-main",
    "transport-1-0-extension",
    "transport-1-0-under-v0.5.0-citation",
    "tampered-record-bytes",
    "control-missing-taxon-uri",
    "control-invalid-taxon-uri",
    "pointer-into-ambiguous-history",
}

ENUM_REJECT_REASON = "is not one of"
URI_REQUIRED_REASON = "'uri' is a required property"
URI_PATTERN_REASON = "does not match"
NOT_SUPPLIED_REASON = "was not supplied"
NO_ASSEMBLY_LINK_REASON = "no matching assembly link"
CHECKSUM_MISMATCH_REASON = "File checksum mismatch"

TAXON_CONTROL_VALUE = "https://example.invalid/taxonomy:0000"


def vector_path(vector):
    return (CONFORMANCE / vector["file"]).resolve()


def strict_header(data):
    """The header document of exact bytes, via the toolkit's strict reader."""
    from bioheaders import HEADER, header_text, load_yaml, sequence_parts
    return load_yaml("\n".join(
        header_text(line, b"#~")
        for kind, line in sequence_parts([data], b"#~", gff3=True)
        if kind is HEADER))


def harvest_documented_taxon_uris(vectors):
    """Name -> URI pairs the sealed real-data fixtures document themselves.

    Harvested from the sealed bytes only: a vector whose taxon states BOTH a
    name and a URI documents that identifier for that exact organism name, and
    a URI-less vector stating the same name receives it (completing an
    assignment the fixture already makes - the noncoding-root-gene case names
    Drosophila melanogaster and binds the same GCF_000001215.4 assembly as the
    dmel4 fixtures that document taxid 7227). One URI per name or the harvest
    refuses: an ambiguous documented identifier is never resolved by guessing.
    """
    documented = {}
    sources = {}
    for vector in vectors:
        data = vector_path(vector).read_bytes()
        try:
            taxon = strict_header(data).get("taxon") or {}
        except Exception:  # an unreadable header is the sealed suite's business, not the harvest's
            continue
        name, uri = taxon.get("name"), taxon.get("uri")
        if name and uri:
            if name in documented and documented[name] != uri:
                raise SystemExit(
                    f"documented-taxon harvest contradiction: {name!r} maps to "
                    f"{documented[name]!r} and {uri!r}")
            documented[name] = uri
            sources.setdefault(name, []).append(vector["id"])
    return documented, sources


def twin_record(data):
    return {"size": len(data), "sha256": sha256(data), "checksum": stated_checksum(data)}


def taxonomy_treatment(data, documented, documented_sources):
    taxon = strict_header(data).get("taxon") or {}
    name = taxon.get("name")
    if taxon.get("uri"):
        return {"treatment": "uri-present-documented", "uri": taxon["uri"],
                "note": "real-data or already-identified fixture (documented NCBI taxid); "
                        "derivation does not touch it"}
    if name in documented:
        return {"treatment": "uri-added-documented-repo-evidence", "uri": documented[name],
                "note": f"the fixture names {name!r} without a URI; the identifier is the one "
                        f"the sealed real-data fixtures document for that exact name "
                        f"(stated by: {', '.join(sorted(documented_sources[name])[:4])}); no "
                        "new biological assignment is made"}
    return {"treatment": "synthetic-control-added", "uri": SYNTHETIC_TAXON_URI,
            "note": "fixture states the explicit synthetic taxon label; derivation adds the "
                    "documented synthetic-control identifier (NCBI taxid 32630, 'synthetic "
                    "construct', verified 2026-12-24); no biological assignment is made"}


def pointer_checksums(data):
    """Every distinct predecessor annotationChecksum the file's records state."""
    header = strict_header(data)
    out = sorted({model["predecessor"]["annotationChecksum"]
                  for model in (header.get("x-fhgm-models") or [])
                  if isinstance(model, dict) and (model.get("predecessor") or {}).get("annotationChecksum")})
    return out


def base_expectation(method):
    if method == "as-committed-1-0":
        return {"expect": "reject",
                "reasonContains": [ENUM_REJECT_REASON, URI_REQUIRED_REASON],
                "clause": "candidate schemaVersion enum is exactly [\"2.0\"], so the stated 1.0 "
                          "is rejected, and the file's synthetic taxon states no uri, which "
                          "IdentifiedTaxon requires; the file is evaluated as committed (its "
                          "stated identity is the defect), so derivation adds nothing"}
    return {"expect": "accept",
            "clause": "clause audit 2026-12-24 over all 92 sealed vectors: no candidate-delta "
                      "violation beyond missing taxon.uri, which the derivation supplies "
                      "(documented synthetic control) or the fixture already carries; all "
                      "derivedFrom parents already hold canonical R4 checksums; no "
                      "accessionID/relatedLink/annotationSoftware values exist; the single "
                      "annotationProtocol and identifier values match the new R14/identifier "
                      "patterns; every metadataAuthor/source states a name"}


# FHGM #48: K2 follows the shared v1.0.0 FORMAT.md R14 pattern. Keep this
# closed list tied to the original K2 diagnostics, never to checker output.
R14_LINK_DELTAS = {
    "record-evidence-uri-user-info-without-host": "https://user@/",
    "record-methods-protocol-ftp-user-info-without-host": "ftp://user@/",
}


def integrated_expectation(vector, method):
    """Clause-derived transport/model outcomes for the pinned #49 checker.

    The model verdict uses the checker's own blocked-vs-earned distinction:
    a defect at a prerequisite layer (base selection, base validation, integrity,
    or a failing predecessor) blocks the carrier and yields "not-run"; a defect
    at a K-rule on the carrier itself earns "reject". The sealed lane does not
    distinguish these (its runner reports "reject" for any nonzero exit), so the
    integrated lane is more precise, per the #48/#51 blocked-vs-earned requirement.
    """
    prerequisite_failure = vector["id"] in PREREQUISITE_FAILURE_IDS
    if method == "as-committed-1-0":
        return {
            "selection": "the file cites a registered 1.1/1.2 release and is judged by those "
                         "bytes, exactly as in the sealed lane",
            "transportK1": "reject",
            "model": "not-run" if prerequisite_failure else "reject",
            "reason": vector.get("reason"),
            "basis": "unchanged bytes; the checker under review keeps its 0.1 behaviour for "
                     "registered releases"}
    if method == "citation-preserved":
        return {
            "selection": "reject: raw main is not a registered release and the candidate "
                         "registry must not answer to it (B1)",
            "transportK1": "reject (selection precedes the overlay)",
            "model": "not-run",
            "reason": "which no registered FHGFF3 base release answers to",
            "basis": "#49: reject unsupported, ambiguous, mismatched or missing inputs without "
                     "fallback; identical to the sealed matrix expectation for this vector"}
    expected_model = "pass" if vector["expected"] == "valid" else (
        "not-run" if prerequisite_failure else "reject")
    exp = {
        "selection": f"candidate 2.0 bytes selected by the {CANDIDATE_CITATION} citation",
        "transportK1": "accept (0.2 overlay branch pairing the v1.0.0 citation set with "
                       "schemaVersion 2.0)",
        "model": expected_model,
        "basis": "records, pointers and feature bytes are unchanged by derivation, so K2-K6 "
                 "operate on identical content; supplied predecessors are the unchanged sealed "
                 "originals, each judged by its own cited base (mixed-carrier chain)"}
    if vector["id"] in R14_LINK_DELTAS:
        uri = R14_LINK_DELTAS[vector["id"]]
        if (method != "candidate-rewrite" or expected_model != "reject"
                or vector.get("rule") != "K2"
                or vector.get("reason") != f"{uri!r} does not match"):
            raise DerivationError(f"{vector['id']}: unexpected source for the R14 delta")
        exp["model"] = "pass"
        exp["basis"] = (
            f"FHGM 0.2 K2 (#48): {uri} satisfies format: uri and Specification v1.0.0 "
            "R14. The first character after // is 'u'. The portable pattern does not "
            "require a parsed host. The 0.1 K2 rejection remains sealed.")
    elif vector.get("reason"):
        exp["reason"] = vector["reason"]
    return exp



def build():
    manifest = json.loads(MANIFEST.read_text())
    matrix = json.loads(MATRIX.read_text())
    vectors = manifest["vectors"]
    by_id = {v["id"]: v for v in vectors}
    by_file = {}
    for v in vectors:
        by_file.setdefault(v["file"], v)
    documented, documented_sources = harvest_documented_taxon_uris(vectors)

    # --- carried entries: all 92, exactly once -------------------------------
    carried = []
    twins = {}
    for vector in vectors:
        keep = vector["id"] == "carrier-cites-raw-main"
        data = vector_path(vector).read_bytes()
        derived, method, changes = derive_candidate(
            data, checksum_outcome=vector["layers"]["checksum"], keep_citation=keep,
            documented_taxon_uris=documented)
        twins[vector["id"]] = derived
        entry = {
            "id": vector["id"],
            "source": {"vector": vector["id"], "file": vector["file"],
                       "sha256": vector["bytes"]["sha256"], "size": vector["bytes"]["size"],
                       "statedChecksum": vector["checksum"]},
            "derivation": {"method": method, "keepCitation": keep, "changes": changes},
            "twin": twin_record(derived),
            "applicability": ("carried as committed: the file's stated FHGFF3 1.0 identity is "
                              "the defect, so there is no 2.0 form of the claim"
                              if method == "as-committed-1-0" else
                              "carried: the unchanged URI tests the 0.1 to 0.2 K2 rule change"
                              if vector["id"] in R14_LINK_DELTAS else
                              "carried: the sealed defect and every record byte survive "
                              "derivation, so the case tests the same claim on a 2.0 carrier"),
            "sealedExpectation": {"expected": vector["expected"], "rule": vector.get("rule"),
                                  "rules": vector.get("rules"), "reason": vector.get("reason")},
            "taxonomy": taxonomy_treatment(data, documented, documented_sources),
            "layers": {"base": base_expectation(method),
                       "integrity": vector["layers"]["checksum"],
                       "gff3": vector["layers"]["gff3"]},
            "expectedWhenIntegrated": integrated_expectation(vector, method),
        }
        context = (vector.get("context") or {}).get("predecessors")
        if context:
            entry["context"] = {
                "predecessors": [
                    {"file": rel, "supply": "unchanged sealed original",
                     "sha256": by_file[rel]["bytes"]["sha256"],
                     "statedChecksum": by_file[rel]["checksum"]}
                    for rel in context],
                "policy": "mixed-carrier history: a 2.0 successor citing original 1.1/1.2 "
                          "predecessors, per the #48 policy and existing K6 checks",
            }
        carried.append(entry)

    # --- relink ledger: per predecessor file, original -> converted identity --
    predecessor_files = {}
    for vector in vectors:
        for rel in (vector.get("context") or {}).get("predecessors", []):
            predecessor_files.setdefault(rel, []).append(vector["id"])
    ledger_entries = []
    for rel, users in sorted(predecessor_files.items()):
        source = by_file[rel]
        original = vector_path(source).read_bytes()
        converted = twins[source["id"]]
        ledger_entries.append({
            "predecessorFile": rel,
            "predecessorVectors": sorted(users),
            "original": {"sha256": sha256(original), "size": len(original),
                         "statedChecksum": stated_checksum(original)},
            "converted": twin_record(converted),
            "mapping": {"from": stated_checksum(original), "to": stated_checksum(converted)},
        })
    froms = [e["mapping"]["from"] for e in ledger_entries]
    tos = [e["mapping"]["to"] for e in ledger_entries]
    if len(set(froms)) != len(froms) or len(set(tos)) != len(tos):
        raise SystemExit("ledger contradiction: a checksum is mapped twice")
    ledger_by_from = {e["mapping"]["from"]: e for e in ledger_entries}

    # --- #51 history variants for the eight positive cases --------------------
    positive_history = [v for v in vectors if v["expected"] == "valid"
                        and (v.get("context") or {}).get("predecessors")]
    if len(positive_history) != 8:
        raise SystemExit(f"expected exactly eight positive history cases, found "
                         f"{len(positive_history)}")
    history = []
    extra_derivations = {}
    for vector in positive_history:
        vid = vector["id"]
        data = vector_path(vector).read_bytes()
        pointers = pointer_checksums(data)
        if not pointers:
            raise SystemExit(f"{vid}: positive history case states no pointer")
        for pointer in pointers:
            if pointer not in ledger_by_from:
                raise SystemExit(f"{vid}: absent ledger mapping for pointer {pointer} - an "
                                 "absent mapping must refuse, never guess")
        converted_preds = [{"file": e["predecessorFile"], "supply": "candidate-converted twin",
                            "sha256": e["converted"]["sha256"],
                            "statedChecksum": e["converted"]["checksum"]}
                           for e in ledger_entries
                           if e["predecessorFile"] in (vector["context"]["predecessors"])]
        # 1. stale pointer + only converted predecessors supplied -> earned K6
        #    unresolvable (the projection's identity finding, executed).
        history.append({
            "id": f"{vid}-stale-converted",
            "case": vid,
            "kind": "stale-pointer-converted-predecessor",
            "carrier": {"derivation": "carried candidate twin, original pointer(s) retained",
                        **twin_record(twins[vid])},
            "predecessors": converted_preds,
            "pointers": pointers,
            "layers": {"base": {"expect": "accept", "clause": "same bytes as the carried twin"},
                       "integrity": "verify", "gff3": vector["layers"]["gff3"]},
            "expectedWhenIntegrated": {
                "model": "reject", "reasonContains": NOT_SUPPLIED_REASON,
                "basis": "K6 keys predecessors by stated checksum; the converted file states a "
                         "recomputed checksum, so the original pointer matches no supplied "
                         "snapshot: an earned K6 rejection (unresolvable), distinct from a "
                         "blocked prerequisite"},
        })
        # 2. explicit ledger-backed relinking to the converted predecessors.
        relinked, _, changes = derive_candidate(
            data, checksum_outcome="verify",
            keep_citation=(vid == "carrier-cites-raw-main"),
            relinks=[ledger_by_from[p]["mapping"] for p in pointers],
            documented_taxon_uris=documented)
        extra_derivations[f"{vid}-relinked"] = relinked
        history.append({
            "id": f"{vid}-relinked",
            "case": vid,
            "kind": "explicit-ledger-relinked",
            "carrier": {"derivation": "candidate twin with pointer(s) relinked through the "
                                      "verified ledger, checksum recomputed after the rewrite",
                        **twin_record(relinked)},
            "predecessors": converted_preds,
            "relinks": [{"from": ledger_by_from[p]["mapping"]["from"],
                         "to": ledger_by_from[p]["mapping"]["to"]} for p in pointers],
            "pointers": [ledger_by_from[p]["mapping"]["to"] for p in pointers],
            "layers": {"base": {"expect": "accept",
                                "clause": "identity rewrite plus ledger-verified pointer "
                                          "rewrite; no other byte changes"},
                       "integrity": "verify", "gff3": vector["layers"]["gff3"]},
            "expectedWhenIntegrated": {
                "model": "pass", "reasonContains": "resolvable",
                "basis": "the relinked pointer cites the converted predecessor's actual stated "
                         "checksum; model ID, model version, assembly link and record reference "
                         "are unchanged, so the existing K6 predicates resolve"},
        })

    # --- three-snapshot relinked chain, oldest-first (opaque a -> b -> a) -----
    a_initial = by_id["opaque-version-a-initial"]
    b_successor = by_id["opaque-version-b-successor"]
    a_reused = by_id["opaque-version-a-reused"]
    step_a = twins["opaque-version-a-initial"]                     # no pointer; converts alone
    step_b, _, _ = derive_candidate(                               # relink to step A identity
        vector_path(b_successor).read_bytes(), checksum_outcome="verify",
        relinks=[{"from": stated_checksum(vector_path(a_initial).read_bytes()),
                  "to": stated_checksum(step_a)}],
        documented_taxon_uris=documented)
    step_c, _, _ = derive_candidate(                               # relink to step B' identity
        vector_path(a_reused).read_bytes(), checksum_outcome="verify",
        relinks=[{"from": stated_checksum(vector_path(b_successor).read_bytes()),
                  "to": stated_checksum(step_b)}],
        documented_taxon_uris=documented)
    extra_derivations["opaque-chain-step-b-relinked"] = step_b
    extra_derivations["opaque-chain-step-c-relinked"] = step_c
    chain = {
        "id": "opaque-chain-three-snapshots-relinked",
        "kind": "multi-snapshot-relink-chain",
        "description": "Worked multi-snapshot example: three snapshots (A initial, B successor "
                       "citing A, A-reused citing B) converted and relinked OLDEST-FIRST with "
                       "every identity verified at its step: A converts alone; B relinks to A's "
                       "converted stated checksum and recomputes; C relinks to B's RELINKED "
                       "stated checksum (not B's plain conversion - the relink changes B's "
                       "bytes) and recomputes. Each step's stated checksum is verified to cover "
                       "its derived bytes before the next step consumes it.",
        "steps": [
            {"order": 1, "file": a_initial["file"], "role": "chain base (no predecessor claim)",
             "identity": twin_record(step_a),
             "verified": "stated checksum recomputed over derived bytes"},
            {"order": 2, "file": b_successor["file"], "role": "successor of step 1",
             "relink": {"from": stated_checksum(vector_path(a_initial).read_bytes()),
                        "to": stated_checksum(step_a)},
             "identity": twin_record(step_b),
             "verified": "stated checksum recomputed after the pointer rewrite"},
            {"order": 3, "file": a_reused["file"], "role": "successor of step 2",
             "relink": {"from": stated_checksum(vector_path(b_successor).read_bytes()),
                        "to": stated_checksum(step_b)},
             "identity": twin_record(step_c),
             "verified": "stated checksum recomputed after the pointer rewrite"},
        ],
        "checks": [
            {"id": "opaque-chain-step-b-relinked", "carrier": twin_record(step_b),
             "predecessors": [{"supply": "step 1 converted", **twin_record(step_a)}],
             "layers": {"base": {"expect": "accept", "clause": "identity+pointer rewrite only"},
                        "integrity": "verify", "gff3": b_successor["layers"]["gff3"]},
             "expectedWhenIntegrated": {"model": "pass", "reasonContains": "resolvable",
                                        "basis": "pointer cites step 1's converted identity; "
                                                 "version A->B differs; assembly and reference "
                                                 "unchanged"}},
            {"id": "opaque-chain-step-c-relinked", "carrier": twin_record(step_c),
             "predecessors": [{"supply": "step 1 converted", **twin_record(step_a)},
                              {"supply": "step 2 relinked", **twin_record(step_b)}],
             "layers": {"base": {"expect": "accept", "clause": "identity+pointer rewrite only"},
                        "integrity": "verify", "gff3": a_reused["layers"]["gff3"]},
             "expectedWhenIntegrated": {"model": "pass", "reasonContains": "resolvable",
                                        "basis": "pointer cites step 2's RELINKED identity; the "
                                                 "supplied step 2 record's own pointer (to step "
                                                 "1) is a predecessor-side claim and is not "
                                                 "re-evaluated, exactly as in the sealed lane"}},
        ],
    }
    # --- tampered converted predecessor: blocked prerequisite, not rejection --
    snap_v1_vector = next(v for v in vectors
                          if v["file"] == "../examples/model/snapshot-v1.fhgff3.gff3")
    snap_v1_twin = twins[snap_v1_vector["id"]]
    tampered_pred = tamper_converted(snap_v1_twin)
    extra_derivations["control-tampered-converted-predecessor"] = tampered_pred
    relinked_carrier = extra_derivations["revision-resolves-supplied-history-relinked"]
    tamper_case = {
        "id": "history-tampered-converted-predecessor",
        "case": "revision-resolves-supplied-history",
        "kind": "tampered-predecessor-blocked-prerequisite",
        "carrier": {"derivation": "the -relinked twin of revision-resolves-supplied-history "
                                  "(pointer cites the converted snapshot-v1 identity)",
                    **twin_record(relinked_carrier)},
        "predecessors": [{"file": "../examples/model/snapshot-v1.fhgff3.gff3",
                          "supply": "candidate-converted twin, then one payload comment inserted "
                                    "after conversion (labelled tamper control)",
                          **twin_record(tampered_pred)}],
        "layers": {"base": {"expect": "accept", "clause": "the carrier twin is unchanged"},
                   "integrity": "verify (carrier)",
                   "gff3": "accept (the inserted line is a legal GFF3 comment)"},
        "expectedWhenIntegrated": {
            "model": "not-run",
            "reasonContains": CHECKSUM_MISMATCH_REASON,
            "basis": "the tampered predecessor fails its own integrity layer, so the carrier's "
                     "K6 prerequisite is BLOCKED: fullModel is not-run, an explicitly different "
                     "outcome from an earned K6 rejection. Predecessor-side integrity: stated "
                     "checksum no longer covers the tampered bytes (stale)."},
        "predecessorIntegrity": "stale",
    }

    # --- wrong-assembly control under converted history ------------------------
    wrong_assembly_pred, _, wa_changes = derive_candidate(
        vector_path(snap_v1_vector).read_bytes(),
        checksum_outcome="verify",
        replacements=[(CONTROL_ACCESSION_OLD, CONTROL_ACCESSION_NEW, 2)],
        documented_taxon_uris=documented)
    extra_derivations["control-wrong-assembly-predecessor"] = wrong_assembly_pred
    wa_carrier, _, _ = derive_candidate(
        vector_path(by_id["revision-resolves-supplied-history"]).read_bytes(),
        checksum_outcome="verify",
        relinks=[{"from": stated_checksum(vector_path(snap_v1_vector).read_bytes()),
                  "to": stated_checksum(wrong_assembly_pred)}],
        documented_taxon_uris=documented)
    extra_derivations["control-wrong-assembly-carrier"] = wa_carrier
    wrong_assembly_case = {
        "id": "history-wrong-assembly-converted",
        "case": "revision-resolves-supplied-history",
        "kind": "wrong-assembly-under-converted-history",
        "carrier": {"derivation": "candidate twin relinked to the wrong-assembly control "
                                  "predecessor's stated checksum",
                    **twin_record(wa_carrier)},
        "predecessors": [{"file": "../examples/model/snapshot-v1.fhgff3.gff3",
                          "supply": "candidate-converted twin with every SYNTHETIC_ASSEMBLY.1 "
                                    "occurrence outside the checksum line replaced by the "
                                    "labelled synthetic SYNTHETIC_ASSEMBLY.2 (header and record "
                                    "references move together, so the predecessor is internally "
                                    "consistent and valid on its own)",
                          **twin_record(wrong_assembly_pred)}],
        "controlSubstitutions": wa_changes,
        "layers": {"base": {"expect": "accept", "clause": "identity rewrite, ledger-verified "
                                                          "pointer rewrite, labelled synthetic "
                                                          "accession substitution"},
                   "integrity": "verify", "gff3": "accept"},
        "expectedWhenIntegrated": {
            "model": "reject", "reasonContains": NO_ASSEMBLY_LINK_REASON,
            "basis": "the pointer resolves by checksum, model ID and version, but the "
                     "predecessor's assembly link contradicts the carrier's: an earned K6 "
                     "rejection under converted history"},
    }

    # --- taxonomy controls (both derived from a sealed positive) --------------
    base_vector = by_id["both-reference-forms"]
    base_data = vector_path(base_vector).read_bytes()
    missing_uri, _, m_changes = derive_candidate(base_data, checksum_outcome="verify",
                                                 add_taxon_uri=False,
                                                 documented_taxon_uris=documented)
    invalid_uri, _, i_changes = derive_candidate(base_data, checksum_outcome="verify",
                                                 taxon_uri_override=TAXON_CONTROL_VALUE,
                                                 documented_taxon_uris=documented)
    extra_derivations["control-missing-taxon-uri"] = missing_uri
    extra_derivations["control-invalid-taxon-uri"] = invalid_uri
    controls = [
        {"id": "control-missing-taxon-uri",
         "kind": "taxonomy-control-missing-uri",
         "source": {"vector": "both-reference-forms", "sha256": base_vector["bytes"]["sha256"]},
         "derivation": {"method": "candidate-rewrite", "addTaxonUri": False,
                        "changes": m_changes},
         "carrier": twin_record(missing_uri),
         "layers": {"base": {"expect": "reject", "reasonContains": URI_REQUIRED_REASON,
                             "clause": "IdentifiedTaxon requires uri; this control preserves "
                                       "the pre-2.0 shape so the requirement is observed "
                                       "directly"},
                    "integrity": "verify", "gff3": base_vector["layers"]["gff3"]},
         "expectedWhenIntegrated": {
             "model": "not-run", "reasonContains": URI_REQUIRED_REASON,
             "basis": "the candidate base rejects before any model rule runs"}},
        {"id": "control-invalid-taxon-uri",
         "kind": "taxonomy-control-invalid-uri",
         "source": {"vector": "both-reference-forms", "sha256": base_vector["bytes"]["sha256"]},
         "derivation": {"method": "candidate-rewrite", "taxonUriOverride": TAXON_CONTROL_VALUE,
                        "changes": i_changes},
         "carrier": twin_record(invalid_uri),
         "controlValue": {"uri": TAXON_CONTROL_VALUE,
                          "note": "example.invalid is reserved (RFC 2606) and the value matches "
                                  "no documented identifier system: a shape control, not a "
                                  "biological claim"},
         "layers": {"base": {"expect": "reject", "reasonContains": URI_PATTERN_REASON,
                             "clause": "IdentifiedTaxon.uri admits only the documented NCBI/ITIS "
                                       "URL forms; any other host or shape is rejected"},
                    "integrity": "verify", "gff3": base_vector["layers"]["gff3"]},
         "expectedWhenIntegrated": {
             "model": "not-run", "reasonContains": URI_PATTERN_REASON,
             "basis": "the candidate base rejects before any model rule runs"}},
    ]

    # --- derivation guards: fail-closed self-tests the runner executes --------
    guards = [
        {"id": "guard-absent-ledger-mapping",
         "refuses": "relinking a pointer whose checksum has no ledger entry",
         "expectedError": "absent ledger mapping"},
        {"id": "guard-contradictory-ledger",
         "refuses": "a ledger holding two mappings from one original checksum",
         "expectedError": "contradiction"},
        {"id": "guard-self-identity-relink",
         "refuses": "a relink whose source value occurs in the file's own checksum line",
         "expectedError": "refusing to relink a file's own identity"},
        {"id": "guard-ambiguous-pointer-occurrence",
         "refuses": "a relink whose source value occurs zero or more than once outside the "
                    "checksum line",
         "expectedError": "exactly one pointer occurrence"},
        {"id": "guard-real-taxon-no-fabrication",
         "refuses": "adding the synthetic-control URI to a real-named taxon that lacks one",
         "expectedError": "no fabricated biological assignments"},
        {"id": "guard-reconversion-refused",
         "refuses": "re-deriving already-converted bytes: the schemaVersion guard fires (the "
                    "line no longer states 1.1/1.2) before the vacuous-twin backstop, so a "
                    "converted file is never silently 'reconverted'",
         "expectedError": "did not move to 2.0"},
        {"id": "guard-tamper-requires-valid-conversion",
         "refuses": "tampering a file whose checksum does not verify",
         "expectedError": "whose checksum verifies first"},
    ]

    # --- #51 control-class mapping onto carried mixed-carrier twins -----------
    control_mapping = {
        "missing-history": {"carried": "stale-pointer-absent-history",
                            "note": "2.0 successor twin, no predecessor supplied: earned K6 "
                                    "unresolvable"},
        "ambiguous-history": {"carried": "pointer-into-ambiguous-history",
                              "note": "2.0 successor twin, ambiguous supplied history: the "
                                      "sealed K3-ambiguity expectation carries unchanged"},
        "wrong-version-history": {"carried": "predecessor-version-mismatch",
                                  "note": "2.0 successor twin citing a version the predecessor "
                                          "does not record"},
        "wrong-version-reuse": {"carried": "predecessor-version-reused",
                                "note": "2.0 successor twin reusing the predecessor's version"},
        "wrong-assembly-history": {"carried": "pointer-assembly-link-differs",
                                   "note": "2.0 successor twin, assembly link contradiction "
                                           "against an unchanged original predecessor"},
        "record-reference-differs": {"carried": "pointer-record-reference-differs",
                                     "note": "record-level reference contradiction carries"},
        "converted-history-wrong-assembly": {"history": "history-wrong-assembly-converted",
                                             "note": "new: earned K6 assembly rejection under "
                                                     "converted, internally consistent history"},
        "converted-history-stale-pointer": {"history": "*-stale-converted (all eight cases)",
                                            "note": "new: earned K6 unresolvable when only "
                                                    "converted predecessors are supplied"},
        "converted-history-tampered": {"history": "history-tampered-converted-predecessor",
                                       "note": "new: BLOCKED prerequisite (predecessor integrity "
                                               "failure), explicitly not an earned rejection"},
    }

    out_manifest = {
        "manifestVersion": 1,
        "lane": "candidate-0.2",
        "status": ("FHGM 0.2 candidate evaluated over FHGFF3 2.0. Expectations come from "
                   "the sealed manifest, K1-K6, shared R14 and the #48 decisions. Full mode "
                   "observes base, integrity and GFF3 independently. Only --integrate-checker "
                   "observes model outcomes. No FHGM release or registration is implied."),
        "candidate": CANDIDATE_PROVENANCE,
        "sources": {
            "manifest": {"file": "../manifest.json", "sha256": sha256(MANIFEST.read_bytes()),
                         "vectors": len(vectors)},
            "baseMatrix": {"file": "../base_matrix.json",
                           "sha256": sha256(MATRIX.read_bytes()),
                           "twins": len(matrix["vectors"])},
        },
        "layers": {
            "base": "the pinned candidate 2.0 schema bytes alone, over the header read by the "
                    "toolkit's strict reader - this lane's own release, exactly as the sealed "
                    "lane's base layer is v0.5.0 alone and the matrix lane's is v0.6.0 alone",
            "integrity": "file-bound SHA-512/256 recomputed over the covered bytes: verify or "
                         "stale, the sealed semantics",
            "gff3": "gff3-validate --no-header over the feature layer; derivation never touches "
                    "feature rows except the labelled tamper control's inserted comment",
            "transport": "K1, the 0.2 overlay branch of the #49 checker: NOT_RUN until "
                         "integration",
            "model": "selection (B1), K2-K6 and fullModel through the #49 checker: NOT_RUN "
                     "until integration; expectedWhenIntegrated records the clause-derived "
                     "outcome the integration must reproduce or explicitly disposition",
        },
        "taxonomy": {
            "policy": "Documented identifiers for real data (the sealed dmel4 fixtures state "
                      "NCBI taxid 7227 Drosophila melanogaster; the S6K fixture states 7217 "
                      "Drosophila ananassae - both already in the sealed bytes, untouched). "
                      "Explicit synthetic control for synthetic fixtures: NCBI taxid 32630, "
                      "scientific name 'synthetic construct', added only where the fixture "
                      "states the sealed suites' synthetic label. Missing-URI and invalid-URI "
                      "controls preserve and exercise the requirement. One vector "
                      "(noncoding-root-gene) names Drosophila melanogaster and binds the same "
                      "GCF_000001215.4 assembly as the dmel4 fixtures without stating a URI; "
                      "it receives the identifier those fixtures document for that exact name "
                      "(harvested from the sealed bytes, one URI per name or refusal). No "
                      "biological assignment is fabricated anywhere in this lane.",
            "syntheticControlVerification": {
                "taxid": 32630, "scientificName": "synthetic construct",
                "source": "NCBI Taxonomy via the datasets v2 API",
                "url": "https://api.ncbi.nlm.nih.gov/datasets/v2/taxonomy/taxon/32630",
                "verified": "2026-12-24",
                "receipt": "provenance.json ncbiSyntheticConstructReceipt",
            },
            "documentedHarvest": {
                name: {"uri": uri, "statedBy": sorted(documented_sources[name])}
                for name, uri in sorted(documented.items())},
            "controlValue": {
                "uri": TAXON_CONTROL_VALUE,
                "note": "example.invalid is reserved (RFC 2606); the invalid-uri control is a "
                        "shape control, not a biological claim"},
        },
        "derivationMethods": {
            "candidate-rewrite": "citation -> v1.0.0 w3id, schemaVersion -> 2.0 (source quoting "
                                 "style preserved), synthetic taxon.uri added when missing, "
                                 "checksum recomputed (stale cases keep their stated digest)",
            "citation-preserved": "as candidate-rewrite but the citation stays: the citation IS "
                                  "the defect (raw main), so it must fail at selection, not at "
                                  "the base schema",
            "as-committed-1-0": "no rewrite: the stated FHGFF3 1.0 identity is the defect",
        },
        "projectionCrossCheck": {
            "note": "The 2026-12-24 read-only projection (issue-review/fhgm-02-carrier-"
                    "20261224) rewrote identity lines to double-quoted style; this lane "
                    "preserves each source's quoting style, per the sealed matrix discipline. "
                    "For s6k-derived-record-fixture (already double-quoted) the derivations are "
                    "byte-identical: stated checksum +fo95wDix/U2QIL2xf/8kaYjzh45WOKFPuUxBsf+"
                    "Ebo= in both. For the dmel4 pair the projection's exact checksums "
                    "(GrJQffCl..., epAruQ//...) are reproduced byte-for-byte by the "
                    "double-quoted variant of the same three-line rewrite, confirmed by "
                    "reconstruction; the difference is quoting style only, and this lane's own "
                    "digests are sealed here and re-derived on every run.",
        },
        "carried": carried,
        "controls": controls,
        "history": {
            "cases": [v["id"] for v in positive_history],
            "variants": history,
            "chain": chain,
            "additionalControls": [tamper_case, wrong_assembly_case],
            "controlMapping": control_mapping,
            "guards": guards,
        },
        "summary": {},
    }
    out_manifest["summary"] = {
        "carriedVectors": len(carried),
        "carriedValid": sum(1 for e in carried if e["sealedExpectation"]["expected"] == "valid"),
        "carriedInvalid": sum(1 for e in carried if e["sealedExpectation"]["expected"] == "invalid"),
        "derivationMethods": {
            method: sum(1 for e in carried if e["derivation"]["method"] == method)
            for method in ("candidate-rewrite", "citation-preserved", "as-committed-1-0")},
        "taxonomyTreatments": {
            treatment: sum(1 for e in carried if e["taxonomy"]["treatment"] == treatment)
            for treatment in ("uri-present-documented", "uri-added-documented-repo-evidence",
                              "synthetic-control-added")},
        "expectedBaseAccepts": sum(1 for e in carried
                                   if e["layers"]["base"]["expect"] == "accept"),
        "expectedBaseRejects": sum(1 for e in carried
                                   if e["layers"]["base"]["expect"] == "reject"),
        "controls": len(controls),
        "historyVariants": len(history),
        "historyChainChecks": len(chain["checks"]),
        "historyAdditionalControls": len([tamper_case, wrong_assembly_case]),
        "ledgerEntries": len(ledger_entries),
        "guards": len(guards),
        "modelLayerState": "NOT_RUN blocked-prerequisite without --integrate-checker (expected "
                           "outcomes recorded per entry)",
    }

    ledger = {
        "ledgerVersion": 1,
        "status": ("Test-only explicit relinking ledger (issue #51). Maps each sealed "
                   "predecessor file's original stated checksum to the stated checksum of its "
                   "candidate-lane conversion. Relinking is explicit, oldest-first, "
                   "ledger-verified and recomputes every affected checksum; it never rewrites "
                   "a historical record in place, and resolution makes no curator decision. "
                   "Production migration remains refused (Tools migrate working-record "
                   "safeguard)."),
        "entries": ledger_entries,
    }
    return out_manifest, ledger, extra_derivations


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true",
                        help="compare a fresh build with the committed records and exit nonzero "
                             "on any difference")
    args = parser.parse_args()
    out_manifest, ledger, _ = build()
    rendered_manifest = json.dumps(out_manifest, indent=2) + "\n"
    rendered_ledger = json.dumps(ledger, indent=2) + "\n"
    if args.check:
        ok = True
        for path, rendered in ((OUT_MANIFEST, rendered_manifest), (OUT_LEDGER, rendered_ledger)):
            if not path.is_file():
                print(f"missing committed record: {path.name}")
                ok = False
            elif path.read_text() != rendered:
                print(f"STALE committed record: {path.name} differs from a fresh build")
                ok = False
            else:
                print(f"fresh: {path.name}")
        raise SystemExit(0 if ok else 1)
    OUT_MANIFEST.write_text(rendered_manifest)
    OUT_LEDGER.write_text(rendered_ledger)
    summary = out_manifest["summary"]
    print(f"built {OUT_MANIFEST.name}: {summary['carriedVectors']} carried "
          f"({summary['carriedValid']} valid / {summary['carriedInvalid']} invalid), "
          f"{summary['controls']} controls, {summary['historyVariants']} history variants, "
          f"{summary['historyChainChecks']} chain checks, {summary['ledgerEntries']} ledger "
          f"entries, {summary['guards']} guards")
    print(f"built {OUT_LEDGER.name}")


if __name__ == "__main__":
    try:
        main()
    except DerivationError as error:
        raise SystemExit(f"derivation guard: {error}")
