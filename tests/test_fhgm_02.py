# SPDX-License-Identifier: MPL-2.0
"""FHGM 0.2 candidate: carrier selection, candidate admission, portable links and history.

Owns the checker-side behaviour added for FHGM-Specification#48/#49:

* the default 0.1 lane is unchanged and refuses a 2.0 carrier with no fallback;
* the candidate FHGFF3 2.0 bytes of the OPEN Specification PR #331 are admitted
  ONLY through --allow-candidate-bases, ONLY at the exact registered digest,
  and ONLY on a --fhgm 0.2 run;
* the 0.2 model contract changes acceptance ONLY at the documented deltas;
* a 2.0 successor may resolve an unchanged 1.1 predecessor, while any drift in
  the pointed bytes still refuses (exact identity, never a silent relink).

Needs the checker environment (``fair-bioheaders``, ``jsonschema``, ``PyYAML``).
Base bytes come from the environment - ``FHGM_BASE_V050``, ``FHGM_BASE_V060``
and ``FHGM_CANDIDATE_V1`` - and every supplied file is re-digest-checked here:
an absent path skips (not evidence), a path holding other bytes FAILS CLOSED.
CI (workflow model-candidate-02) provides them from their recorded immutable
revisions; locally, retrieve them per development/conformance/provenance.json
and development/model/base-schemas-fhgff3-2.0-candidate.json.
"""

from base64 import b64encode
from hashlib import new as hash_new
from hashlib import sha256
import importlib.util
import io
import json
import os
from contextlib import redirect_stdout
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
MODEL = ROOT / "development" / "model"
CONFORMANCE = ROOT / "development" / "conformance"
CHECKER = MODEL / "validate_fhgm.py"
CANDIDATE_REGISTRY = MODEL / "base-schemas-fhgff3-2.0-candidate.json"
PROVISIONAL = "https://w3id.org/fair-bioheaders/fhgff3/v1.0.0"

CANDIDATE_SHA256 = "976d195f302dc9acaf86335106a58681c699afd6aa7b0528ce64b2f6f1a7a052"
CANDIDATE_COMMIT = "7f7c395479a8e99462087ef645328cdbaf2acebf"
V050_SHA256 = "20ce320f5d706f11ed21cdece4dfb56e3568b50be126e25b4016f46f2e8e416c"
V060_SHA256 = "1942be4cefc8b3a2537942c2252b45fbcef87a5532486e4fd0f5d4c540e0fbf9"
DMEL_DIR = ROOT / "development" / "examples" / "dmel4"
DMEL_V1 = DMEL_DIR / "Dmel_CG11076-Mpv17.snapshot-v1.fhgff3.gff3"
DMEL_V2 = DMEL_DIR / "Dmel_CG11076-Mpv17.snapshot-v2.fhgff3.gff3"

_env = importlib.util.spec_from_file_location("fhgm_validate_under_test", CHECKER)
checker = importlib.util.module_from_spec(_env)
HAVE_DEPS = False
try:
    import jsonschema  # noqa: F401  (presence gate only; the checker imports its own)
    import bioheaders  # noqa: F401
    import yaml  # noqa: F401
    _env.loader.exec_module(checker)
    HAVE_DEPS = True
except ImportError:
    checker = None


def base(env, expected_sha256):
    """The recorded bytes at ``env``, or None when not supplied. Other bytes fail."""
    raw = os.environ.get(env)
    if raw is None or not Path(raw).is_file():
        return None
    observed = sha256(Path(raw).read_bytes()).hexdigest()
    if observed != expected_sha256:
        raise AssertionError(f"{env}: bytes do not match the recorded digest "
                             f"(expected {expected_sha256}, observed {observed}); never substitute")
    return Path(raw)


def project_2_0(text):
    """The readiness projection (issue-review/fhgm-02-carrier-20261224): cite the
    provisional identity, state 2.0, recompute the file-bound checksum over the
    exact projected bytes."""
    new = re.sub(r"(?m)^#~schema: .*$", f"#~schema: {PROVISIONAL}", text, count=1)
    new = re.sub(r"(?m)^#~schemaVersion: .*$", "#~schemaVersion: '2.0'", new, count=1)
    match = re.search(r"(?m)^#~checksum: [^\n]*\n", new)
    payload = new[: match.start()] + new[match.end():]
    ctx = hash_new("sha512_256")
    ctx.update(payload.encode())
    checksum = b64encode(ctx.digest()).decode()
    return new[: match.start()] + f"#~checksum: {checksum}\n" + new[match.end():]


class CheckerCase(unittest.TestCase):
    """Skip-if-absent for the checker environment; bases verified when used."""

    bases = {}

    @classmethod
    def setUpClass(cls):
        if not HAVE_DEPS:
            return
        cls.bases = {}
        for env, digest in (("v050", V050_SHA256), ("v060", V060_SHA256),
                            ("candidate", CANDIDATE_SHA256)):
            path = base({"v050": "FHGM_BASE_V050", "v060": "FHGM_BASE_V060",
                         "candidate": "FHGM_CANDIDATE_V1"}[env], digest)
            if path is not None:
                cls.bases[env] = path

    def require(self, *which):
        if not HAVE_DEPS:
            self.skipTest("checker dependencies unavailable")
        missing = [w for w in which if w not in self.bases]
        if missing:
            self.skipTest(f"recorded base bytes not supplied via environment: {', '.join(missing)}")
        return [self.bases[w] for w in which]

    def evaluate(self, file, which, priors=(), *, contract="0.1", candidate=False):
        bases = [self.bases[w] for w in which]
        with redirect_stdout(io.StringIO()) as out:
            receipt, code, message = checker.evaluate(Path(file), bases, list(priors),
                                                      contract=contract,
                                                      allow_candidate=candidate)
        return receipt, code, message, out.getvalue()


class Registry(unittest.TestCase):
    """Candidate-registry integrity: stdlib-only, runs in every lane."""

    def test_candidate_registry_is_marked_and_exact(self):
        document = json.loads(CANDIDATE_REGISTRY.read_text())
        self.assertTrue(document["candidate"])
        self.assertEqual(1, len(document["bases"]))
        entry = document["bases"][0]
        self.assertEqual(CANDIDATE_SHA256, entry["sha256"])
        self.assertEqual(CANDIDATE_COMMIT, entry["ref"])
        self.assertEqual(331, entry["pullRequest"])
        self.assertIsNone(entry["tagObject"])
        self.assertEqual("2.0", entry["schemaVersion"])
        self.assertIn(PROVISIONAL, entry["schemaUrls"])
        self.assertNotIn("main", entry["ref"])

    def test_released_registry_holds_no_candidate_trace(self):
        released = json.loads((MODEL / "base-schemas.json").read_text())
        urls = {u for b in released["bases"] for u in b["schemaUrls"]}
        self.assertNotIn(PROVISIONAL, urls)
        self.assertNotIn(CANDIDATE_SHA256, {b["sha256"] for b in released["bases"]})
        self.assertEqual({"1.1", "1.2"}, {b["schemaVersion"] for b in released["bases"]})

    def test_candidate_bytes_digest_matches_the_identity_recorded_everywhere(self):
        # The PR #331 head and digest on #49, in Bob's coordination post and in
        # the candidate registry must be one fact, not three claims.
        raw = os.environ.get("FHGM_CANDIDATE_V1")
        if raw is None:
            self.skipTest("candidate bytes not supplied")
        self.assertEqual(CANDIDATE_SHA256, sha256(Path(raw).read_bytes()).hexdigest())


class ShadowAndAmbiguity(CheckerCase):
    def test_candidate_never_shadows_a_released_digest(self):
        self.require("v050")
        with tempfile.TemporaryDirectory() as directory:
            document = json.loads(CANDIDATE_REGISTRY.read_text())
            document["bases"][0]["sha256"] = V050_SHA256
            forged = Path(directory) / "forged.json"
            forged.write_text(json.dumps(document))
            original = checker.CANDIDATE_REGISTRY
            checker.CANDIDATE_REGISTRY = forged
            try:
                with self.assertRaisesRegex(ValueError, "never shadow"):
                    checker.load_registry(allow_candidate=True)
            finally:
                checker.CANDIDATE_REGISTRY = original

    def test_a_shared_provisional_identity_refuses_ambiguously(self):
        self.require("v050")
        registry = checker.load_registry(allow_candidate=True)
        for record in registry.values():
            if not record.get("candidate"):
                record["schemaUrls"] = list(record["schemaUrls"]) + [PROVISIONAL]
        with self.assertRaisesRegex(ValueError, "more than one registered"):
            checker.choose_base({"schema": PROVISIONAL}, [], registry=registry)


class Selection(CheckerCase):
    def setUp(self):
        if not HAVE_DEPS:
            self.skipTest("checker dependencies unavailable")

    def test_overlay_02_keeps_the_released_branches_and_adds_one_closed_candidate_branch(self):
        from jsonschema import Draft202012Validator
        overlay01 = json.loads((MODEL / "fhgm-draft.schema.json").read_text())
        overlay02 = json.loads((MODEL / "fhgm-draft-0.2.schema.json").read_text())
        self.assertEqual(overlay01["anyOf"], overlay02["anyOf"][:2])
        self.assertEqual(overlay01["required"], overlay02["required"])
        self.assertEqual(overlay01["properties"], overlay02["properties"])
        validator01 = Draft202012Validator(overlay01)
        validator02 = Draft202012Validator(overlay02)
        models = {"x-fhgm-models": [{}]}
        # 0.1 refuses the candidate pairing; 0.2 accepts it.
        with self.assertRaises(Exception):
            validator01.validate({"schema": PROVISIONAL, "schemaVersion": "2.0", **models})
        validator02.validate({"schema": PROVISIONAL, "schemaVersion": "2.0", **models})
        # Released carriers keep answering in 0.2 exactly as in 0.1.
        for branch in overlay01["anyOf"]:
            stated = branch["properties"]["schemaVersion"]
            for version in stated.get("enum") or [stated["const"]]:
                for url in branch["properties"]["schema"]["enum"]:
                    validator01.validate({"schema": url, "schemaVersion": version, **models})
                    validator02.validate({"schema": url, "schemaVersion": version, **models})
        # Contradictory candidate pairings refuse.
        for bad in ("1.1", "1.2", "1.0"):
            with self.assertRaises(Exception):
                validator02.validate({"schema": PROVISIONAL, "schemaVersion": bad, **models})
        # A header alone earns no model verdict in either overlay.
        with self.assertRaises(Exception):
            validator02.validate({"schema": PROVISIONAL, "schemaVersion": "2.0"})


class CandidateLanes(CheckerCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if not HAVE_DEPS:
            return
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.carrier_v1 = Path(directory.name) / "carrier-v1.fhgff3.gff3"
        cls.carrier_v1.write_text(project_2_0(DMEL_V1.read_text()))
        cls.successor_v2 = Path(directory.name) / "carrier-v2.fhgff3.gff3"
        cls.successor_v2.write_text(project_2_0(DMEL_V2.read_text()))

    def test_projection_actually_rewrites_the_carrier(self):
        self.require("v050", "candidate")
        text = self.carrier_v1.read_text()
        self.assertIn(PROVISIONAL, text)
        self.assertIn("#~schemaVersion: '2.0'", text)
        self.assertNotIn("v0.5.0", text)

    def test_01_refuses_the_candidate_carrier_without_fallback(self):
        self.require("v050")
        receipt, code, message, _ = self.evaluate(self.carrier_v1, ["v050"])
        self.assertEqual(1, code)
        self.assertEqual("refused", receipt["status"])
        self.assertEqual("0.1", receipt["fhgmContract"])
        self.assertFalse(receipt["candidateBasesAllowed"])
        self.assertIn(PROVISIONAL, message)
        self.assertIn("no registered FHGFF3 base release", message)
        self.assertEqual("not-run", receipt["fullModel"]["status"])

    def test_02_without_the_opt_in_flag_refuses_the_same_bytes(self):
        self.require("v050")
        receipt, code, message, _ = self.evaluate(self.carrier_v1, ["v050"], contract="0.2")
        self.assertEqual(1, code)
        self.assertEqual("refused", receipt["status"])
        self.assertIn(PROVISIONAL, message)

    def test_02_with_the_flag_still_requires_the_exact_bytes(self):
        self.require("v050")
        # Candidate bytes NOT supplied: refuse, naming the candidate kind.
        receipt, code, message, _ = self.evaluate(self.carrier_v1, ["v050"],
                                                  contract="0.2", candidate=True)
        self.assertEqual(1, code)
        self.assertIn("candidate", message)
        self.assertIn("not supplied", message)

    def test_unregistered_bytes_are_unknown_bytes(self):
        self.require("v050")
        with tempfile.TemporaryDirectory() as directory:
            tampered = Path(directory) / "not-the-candidate.json"
            tampered.write_bytes(b'{"not": "the candidate"}')
            with self.assertRaisesRegex(ValueError, "not a registered"):
                checker.load_bases([tampered], allow_candidate=True)

    def test_02_admits_the_candidate_and_marks_every_candidate_selection(self):
        self.require("v050", "candidate")
        receipt, code, message, printed = self.evaluate(
            self.carrier_v1, ["v050", "candidate"], contract="0.2", candidate=True)
        self.assertEqual(0, code, message)
        self.assertEqual("evaluated", receipt["status"])
        self.assertEqual("pass", receipt["fullModel"]["status"])
        self.assertTrue(receipt["candidateBasesAllowed"])
        selections = [l for l in printed.splitlines() if l.startswith("Base selection:")]
        self.assertTrue(any("CANDIDATE" in l and CANDIDATE_SHA256[:16] in l
                            for l in selections), printed)
        self.assertTrue(all("CANDIDATE" in l for l in selections),
                        "only the candidate base was cited; every line marked")

    def test_02_still_accepts_both_released_carriers(self):
        self.require("v050", "v060")
        for vector in ("both-reference-forms", "fhr-specification-alias-v0.6.0"):
            file = CONFORMANCE / "vectors" / "valid" / f"{vector}.fhgff3.gff3"
            with self.subTest(vector=vector):
                receipt, code, message, printed = self.evaluate(
                    file, ["v050", "v060"], contract="0.2")
                self.assertEqual(0, code, message)
                for line in printed.splitlines():
                    if line.startswith("Base selection:"):
                        self.assertNotIn("CANDIDATE", line)

    def test_2_0_successor_resolves_an_unchanged_1_1_predecessor(self):
        self.require("v050", "candidate")
        receipt, code, message, printed = self.evaluate(
            self.successor_v2, ["v050", "candidate"], priors=[DMEL_V1],
            contract="0.2", candidate=True)
        self.assertEqual(0, code, message)
        self.assertIn("resolvable (predecessor", printed)
        lines = [l for l in printed.splitlines() if l.startswith("Base selection:")]
        self.assertEqual(2, len(lines))
        self.assertTrue(any("CANDIDATE" in l for l in lines)
                        and any("v0.5.0" in l and "CANDIDATE" not in l for l in lines),
                        "successor judged by candidate bytes, predecessor by its own 1.1")

    def test_a_converted_predecessor_is_not_the_pointed_one(self):
        self.require("v050", "candidate")
        # The projected v1 has a NEW checksum; the successor's pointer names the
        # ORIGINAL one, so K6 must refuse: exact identity, never a silent relink.
        receipt, code, message, _ = self.evaluate(
            self.successor_v2, ["v050", "candidate"], priors=[self.carrier_v1],
            contract="0.2", candidate=True)
        self.assertEqual(1, code)
        self.assertIn("predecessor", message)

    def test_receipt_shape_is_additive_only(self):
        self.require("v050")
        file = CONFORMANCE / "vectors" / "valid" / "both-reference-forms.fhgff3.gff3"
        old, _, _, _ = self.evaluate(file, ["v050"])
        new, _, _, _ = self.evaluate(file, ["v050"], contract="0.2")
        self.assertEqual({"evidenceVersion", "status", "fhgmContract", "candidateBasesAllowed",
                          "snapshots", "fullModel"}, set(old))
        self.assertEqual(set(old), set(new))
        for key in old:
            if key in ("fhgmContract", "candidateBasesAllowed"):
                continue
            self.assertEqual(old[key], new[key], key)

    def test_cli_refuses_the_opt_in_flag_on_0_1(self):
        self.require("v050")
        process = subprocess.run(
            [sys.executable, str(CHECKER), "--fhgm", "0.1", "--allow-candidate-bases",
             "--base-schema", str(self.bases["v050"]), str(self.carrier_v1)],
            capture_output=True, text=True)
        self.assertEqual(2, process.returncode)
        self.assertIn("only to --fhgm 0.2", process.stderr)


class ModelDeltas(CheckerCase):
    """The 0.1 -> 0.2 acceptance delta, table and controls (documented in README.md)."""

    def setUp(self):
        if not HAVE_DEPS:
            self.skipTest("checker dependencies unavailable")
        from jsonschema import Draft202012Validator
        self.v01 = Draft202012Validator(
            json.loads((MODEL / "fhgm-model.schema.json").read_text()),
            format_checker=checker.FORMAT_CHECKER)
        self.v02 = Draft202012Validator(
            json.loads((MODEL / "fhgm-model-0.2.schema.json").read_text()),
            format_checker=checker.FORMAT_CHECKER)

    def record(self, **over):
        r = {"modelId": "g1", "modelVersion": "1", "featureId": "g1",
             "reference": {"annotates": "A" * 42 + "A="}}
        r.update(over)
        return r

    def accepts(self, validator, record):
        try:
            validator.validate(record)
            return True
        except Exception:
            return False

    def check(self, name, record, want01, want02):
        with self.subTest(case=name):
            self.assertIs(self.accepts(self.v01, record), want01, f"0.1: {name}")
            self.assertIs(self.accepts(self.v02, record), want02, f"0.2: {name}")

    def test_delta_table_holds_exactly(self):
        self.check("canonical checksum", self.record(), True, True)
        self.check("non-canonical parent checksum",
                   self.record(reference={"annotates": "A" * 42 + "B="}), True, False)
        self.check("trailing-LF link",
                   self.record(evidence=[{"description": "e", "uri": "https://x.example/a\n"}]),
                   True, False)
        self.check("invisible-character DOI",
                   self.record(publication={"article": "10.1000/x\ufeff"}), True, False)
        self.check("ROR organizational",
                   self.record(contributors=[{"name": "X", "role": "funder",
                                              "uri": "https://ror.org/02ycrh705",
                                              "nameType": "Organizational"}]), False, True)
        self.check("ROR without nameType",
                   self.record(contributors=[{"name": "X", "role": "funder",
                                              "uri": "https://ror.org/02ycrh705"}]), False, True)
        self.check("ORCID on organizational",
                   self.record(contributors=[{"name": "X", "role": "funder",
                                              "uri": "https://orcid.org/0000-0002-1825-0097",
                                              "nameType": "Organizational"}]), True, False)
        self.check("trailing-LF ftp link with user-info",
                   self.record(evidence=[{"description": "e",
                                          "uri": "ftp://user@host.example/x\n"}]), True, False)
        self.check("ORCID personal stays accepted",
                   self.record(contributors=[{"name": "X", "role": "curator",
                                              "uri": "https://orcid.org/0000-0002-1825-0097",
                                              "nameType": "Personal"}]), True, True)

    def test_r14_authority_prefix_depends_on_model_contract(self):
        # Formatted URIs isolate the R14 pattern from format assertion.
        for uri, old, new in (
            ("https://user@/", False, True),
            ("ftp://user@/", False, True),
            ("https://@host/x", True, False),
            ("https://user@host/x", True, True),
            ("https:///path", False, False),
            ("http://:80/x", False, False),
        ):
            for field, record in (
                ("evidence", self.record(evidence=[{"description": "e", "uri": uri}])),
                ("protocol", self.record(methods={"protocol": uri})),
                ("software", self.record(methods={"software": [{"name": "s", "uri": uri}]})),
            ):
                self.check(f"{field}: {uri}", record, old, new)

    def test_shared_edges_are_stable_across_contracts(self):
        refused = ["javascript:void(0)", "data:text/html,x", "file:///tmp/x",
                   "https:///path", "http://?q", "https://a.example/x y",
                   "https://a.example/x\u200b", "https://a.example/\u00e9x",
                   "http://:80/x", "urn:ok:x\u200b"]
        for url in refused:
            self.check(f"refuse {url!r}",
                       self.record(evidence=[{"description": "e", "uri": url}]), False, False)
        accepted = ["http://example.org", "https://example.org/x?a=b#c", "urn:mir:db:x",
                    "doi:10.1000/x", "info:eu-repo/doi/1", "https://a.example",
                    "https://ex.com/a%20b", "ftp://example.org/pub/x",
                    "https://user:pw@host.example:8443/p", "https://[2001:db8::1]:443/x",
                    "https://xn--x-9ia.example/x", "https://ex.example/~path",
                    "https://user@.example/x", "HTTP://ex.example/A"]
        for url in accepted:
            self.check(f"accept {url!r}",
                       self.record(evidence=[{"description": "e", "uri": url}]), True, True)

    def test_portable_pattern_compiles_without_lookarounds(self):
        link02 = json.loads((MODEL / "fhgm-model-0.2.schema.json").read_text())["$defs"]["link"]
        for lookaround in ("(?=", "(?!", "(?<"):
            self.assertNotIn(lookaround, link02["pattern"])  # lookaround-free (#331 row 8)
        self.assertEqual("uri", link02["format"])
        self.assertEqual({"pattern": "\n"}, link02["not"])
        link01 = json.loads((MODEL / "fhgm-model.schema.json").read_text())["$defs"]["link"]
        self.assertIn("(?!", link01["pattern"])  # the lookahead #331 converges away


class FieldIdentity(unittest.TestCase):
    """0.2 adds no fields and changes no shape: stdlib-only, runs everywhere."""

    def test_02_keeps_01_fields_and_requiredness(self):
        m01 = json.loads((MODEL / "fhgm-model.schema.json").read_text())
        m02 = json.loads((MODEL / "fhgm-model-0.2.schema.json").read_text())
        self.assertEqual(m01["required"], m02["required"])
        self.assertEqual(set(m01["properties"]), set(m02["properties"]))
        for field in m01["properties"]:
            shape01, shape02 = m01["properties"][field], m02["properties"][field]
            self.assertEqual(set(shape01.get("properties", shape01) or {}),
                             set(shape02.get("properties", shape02) or {}), field)
        self.assertEqual(m01["$defs"]["text"], m02["$defs"]["text"])
        self.assertEqual(m01["$defs"]["curie"], m02["$defs"]["curie"])
        self.assertEqual(m01["properties"]["predecessor"], m02["properties"]["predecessor"])


if __name__ == "__main__":
    unittest.main()
