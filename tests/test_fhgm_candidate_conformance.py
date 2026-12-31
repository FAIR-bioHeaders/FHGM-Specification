# SPDX-License-Identifier: MPL-2.0
"""Offline integrity checks for the FHGM 0.2 candidate lane (issues #48/#50/#51).

Runs with the standard library alone, alongside test_fhgm_conformance.py, so it
works in every lane where the sealed suite's offline tests work. These tests
never run the checker under test and never evaluate the candidate schema (that
is run_candidate.py's full mode); they verify what a reviewer can check without
it - that the recorded provenance matches the bytes in the tree, that the
candidate manifest accounts for every sealed vector exactly once, that every
recorded identity re-derives from the sealed bytes, that the relink ledger is
consistent and oldest-first-chain-safe, that the derivation guards refuse, and
that the fail-closed checks actually fail closed on tampered records.
"""

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CONFORMANCE = ROOT / "development" / "conformance"
CANDIDATE = CONFORMANCE / "candidate-0.2"
RUNNER = CANDIDATE / "run_candidate.py"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


runner = _load("fhgm_run_candidate", RUNNER)
derive = _load("fhgm_derive_candidate", CANDIDATE / "derive_candidate.py")


def manifest():
    return json.loads((CANDIDATE / "candidate_manifest.json").read_text())


def ledger():
    return json.loads((CANDIDATE / "relink_ledger.json").read_text())


def provenance():
    return json.loads((CANDIDATE / "provenance.json").read_text())


def sealed():
    return json.loads((CONFORMANCE / "manifest.json").read_text())


class TestProvenance(unittest.TestCase):
    def test_lane_modules_match_their_recorded_digests(self):
        modules = provenance()["laneModules"]
        for name in ("derive_candidate.py", "make_candidate_manifest.py", "run_candidate.py",
                     "integrate_checker.py", "integration_contract.json"):
            with self.subTest(module=name):
                data = (CANDIDATE / name).read_bytes()
                self.assertEqual(modules[name]["sha256"], runner.sha256(data))
                self.assertEqual(modules[name]["size"], len(data))

    def test_sealed_inputs_match_their_recorded_digests(self):
        inputs = provenance()["sealedInputs"]
        for name, path in (("manifest", CONFORMANCE / "manifest.json"),
                           ("baseMatrix", CONFORMANCE / "base_matrix.json")):
            with self.subTest(source=name):
                data = path.read_bytes()
                self.assertEqual(inputs[name]["sha256"], runner.sha256(data))
                self.assertEqual(inputs[name]["size"], len(data))

    def test_candidate_pin_is_consistent_everywhere(self):
        prov = provenance()["candidate"]
        cand = manifest()["candidate"]
        self.assertEqual(prov["sha256"], cand["sha256"])
        self.assertEqual(prov["commit"], cand["commit"])
        self.assertEqual(len(prov["sha256"]), 64)
        self.assertIn("NOT a release", prov["status"])

    def test_ncbi_synthetic_construct_receipt_matches_the_derivation_constant(self):
        receipt = provenance()["ncbiSyntheticConstructReceipt"]
        self.assertEqual(receipt["taxid"], 32630)
        self.assertEqual(receipt["scientificName"], "synthetic construct")
        self.assertIn("32630", receipt["url"])
        self.assertEqual(
            manifest()["taxonomy"]["syntheticControlVerification"]["taxid"], 32630)
        self.assertEqual(derive.SYNTHETIC_TAXON_URI,
                         "https://identifiers.org/taxonomy:32630")


class TestAccounting(unittest.TestCase):
    def test_every_sealed_vector_is_carried_exactly_once(self):
        carried = manifest()["carried"]
        sealed_ids = sorted(vector["id"] for vector in sealed()["vectors"])
        self.assertEqual(sorted(entry["id"] for entry in carried), sealed_ids)
        self.assertEqual(len(carried), 92)

    def test_no_duplicate_ids_anywhere_in_the_lane(self):
        m = manifest()
        ids = ([e["id"] for e in m["carried"]] + [c["id"] for c in m["controls"]]
               + [v["id"] for v in m["history"]["variants"]]
               + [c["id"] for c in m["history"]["chain"]["checks"]]
               + [a["id"] for a in m["history"]["additionalControls"]])
        self.assertEqual(len(ids), len(set(ids)))

    def test_each_carried_entry_records_the_full_accounting(self):
        for entry in manifest()["carried"]:
            with self.subTest(vector=entry["id"]):
                for field in ("source", "derivation", "twin", "applicability",
                              "sealedExpectation", "taxonomy", "layers",
                              "expectedWhenIntegrated"):
                    self.assertIn(field, entry)
                for layer in ("base", "integrity", "gff3"):
                    self.assertIn(layer, entry["layers"])
                self.assertIn(entry["derivation"]["method"],
                              ("candidate-rewrite", "citation-preserved", "as-committed-1-0"))
                # sealed polarity and rule citation discipline carry over exactly
                sealed_expected = entry["sealedExpectation"]
                if sealed_expected["expected"] == "valid":
                    self.assertTrue(sealed_expected.get("rules"))
                else:
                    self.assertTrue(sealed_expected.get("rule"))
                    self.assertTrue(sealed_expected.get("reason"))

    def test_model_layer_state_is_explicitly_not_run(self):
        self.assertIn("NOT_RUN", manifest()["summary"]["modelLayerState"])
        self.assertIn("blocked-prerequisite", manifest()["summary"]["modelLayerState"])
        for entry in manifest()["carried"]:
            with self.subTest(vector=entry["id"]):
                self.assertIn("model", entry["expectedWhenIntegrated"])

    def test_only_two_sealed_k2_rejections_become_r14_passes(self):
        changes = {
            "record-evidence-uri-user-info-without-host": "https://user@/",
            "record-methods-protocol-ftp-user-info-without-host": "ftp://user@/",
        }
        original = {v["id"]: v for v in sealed()["vectors"]}
        seen = set()
        for entry in manifest()["carried"]:
            case = entry["id"]
            source = original[case]
            target = entry["expectedWhenIntegrated"]
            with self.subTest(case=case):
                if case in changes:
                    seen.add(case)
                    self.assertEqual(source["rule"], "K2")
                    self.assertEqual(source["expected"], "invalid")
                    self.assertIn(changes[case], source["reason"])
                    self.assertEqual(entry["sealedExpectation"]["reason"], source["reason"])
                    self.assertEqual(target["model"], "pass")
                    self.assertIn("R14", target["basis"])
                    self.assertNotIn("reason", target)
                    self.assertNotIn("reasonContains", target)
                else:
                    self.assertEqual(target["model"] == "pass", source["expected"] == "valid")
        self.assertEqual(seen, set(changes))

    def test_history_covers_exactly_the_eight_positive_pointer_cases(self):
        m = manifest()
        sealed_positive_history = sorted(
            v["id"] for v in sealed()["vectors"]
            if v["expected"] == "valid" and (v.get("context") or {}).get("predecessors"))
        self.assertEqual(sorted(m["history"]["cases"]), sealed_positive_history)
        self.assertEqual(len(sealed_positive_history), 8)
        for case in sealed_positive_history:
            kinds = sorted(v["kind"] for v in m["history"]["variants"] if v["case"] == case)
            self.assertEqual(kinds, ["explicit-ledger-relinked",
                                     "stale-pointer-converted-predecessor"])


class TestLedgerAndChain(unittest.TestCase):
    def test_ledger_is_consistent(self):
        self.assertEqual(runner.validate_ledger(ledger()), [])

    def test_ledger_contradiction_is_refused(self):
        broken = json.loads(json.dumps(ledger()))
        broken["entries"].append(dict(broken["entries"][0]))
        problems = runner.validate_ledger(broken)
        self.assertTrue(any("contradiction" in problem for problem in problems))

    def test_chain_steps_relink_oldest_first_to_verified_identities(self):
        chain = manifest()["history"]["chain"]
        steps = chain["steps"]
        self.assertEqual([s["order"] for s in steps], [1, 2, 3])
        self.assertEqual(steps[1]["relink"]["to"], steps[0]["identity"]["checksum"])
        self.assertEqual(steps[2]["relink"]["to"], steps[1]["identity"]["checksum"])
        # step 3 must NOT cite step 2's plain conversion (the relink changes bytes)
        ledger_by_file = {e["predecessorFile"]: e for e in ledger()["entries"]}
        plain_b = ledger_by_file["vectors/valid/opaque-version-b-successor.fhgff3.gff3"]
        self.assertNotEqual(steps[2]["relink"]["to"], plain_b["converted"]["checksum"])


class TestDerivationAndGuards(unittest.TestCase):
    def test_every_recorded_identity_re_derives_from_the_sealed_bytes(self):
        problems = runner.verify_sources(manifest()["carried"])
        self.assertEqual(problems, [])
        cases, problems = runner.rebuild_cases(manifest(), sealed(), ledger())
        self.assertEqual(problems, [])
        self.assertEqual(len(cases), 114)

    def test_all_recorded_guards_refuse(self):
        self.assertEqual(runner.run_guards(manifest(), sealed(), ledger()), [])

    def test_real_taxon_never_receives_a_fabricated_uri(self):
        sealed_by_id = {v["id"]: v for v in sealed()["vectors"]}
        data = (CONFORMANCE / sealed_by_id["noncoding-root-gene"]["file"]).read_bytes()
        with self.assertRaises(derive.DerivationError) as caught:
            derive.derive_candidate(data, checksum_outcome="verify",
                                    documented_taxon_uris={})
        self.assertIn("no fabricated biological assignments", str(caught.exception))

    def test_stale_sealed_source_refuses_the_lane(self):
        carried = json.loads(json.dumps(manifest()["carried"]))
        carried[0]["source"]["sha256"] = "0" * 64
        problems = runner.verify_sources(carried)
        self.assertTrue(any("sealed source bytes changed" in problem or "!= recorded" in problem
                            for problem in problems))

    def test_structural_defects_fail_closed(self):
        m = manifest()
        broken = json.loads(json.dumps(m))
        broken["carried"].append(dict(broken["carried"][0]))  # duplicate id
        problems = runner.structural_problems(broken, sealed())
        self.assertTrue(any("duplicate" in problem for problem in problems))
        broken = json.loads(json.dumps(m))
        broken["carried"] = broken["carried"][:-1]  # missing vector
        problems = runner.structural_problems(broken, sealed())
        self.assertTrue(any("missing" in problem for problem in problems))
        broken = json.loads(json.dumps(m))
        broken["carried"] = []  # empty suite
        problems = runner.structural_problems(broken, sealed())
        self.assertTrue(any("empty suite" in problem for problem in problems))


class TestDerivationRegressionControls(unittest.TestCase):
    """Regression tests for the reviewed Graphify findings on PR #52."""

    def _minimal(self, taxon_lines, terminator=b"\n", schema_quoted=False):
        schema = (b'"https://w3id.org/fair-bioheaders/fhgff3/v0.5.0"' if schema_quoted
                  else b"https://w3id.org/fair-bioheaders/fhgff3/v0.5.0")
        head = [b"##gff-version 3",
                b"#~schema: " + schema,
                b"#~schemaVersion: '1.1'"] + taxon_lines + [b"#~checksum: pending"]
        payload = [b"toy\tpilot\tgene\t10\t30\t.\t+\t.\tID=toy-a"]
        lines = [line + terminator for line in head + payload]
        body = b"".join(line for line in lines if not line.startswith(b"#~checksum:"))
        import base64
        import hashlib
        digest = base64.b64encode(hashlib.new("sha512_256", body).digest()).decode()
        lines[len(taxon_lines) + 3] = b"#~checksum: " + digest.encode() + terminator
        return b"".join(lines)

    def test_block_taxon_insertion_keeps_the_checksum_line_and_crlf_endings(self):
        data = self._minimal([b"#~taxon:", b"#~  name: Synthetic example"],
                             terminator=b"\r\n")
        out, method, changes = derive.derive_candidate(data, checksum_outcome="verify")
        self.assertEqual(method, "candidate-rewrite")
        self.assertIn(b"#~  uri: https://identifiers.org/taxonomy:32630\r\n", out)
        # the inserted line must not shift the checksum rewrite onto another line
        self.assertEqual(out.count(b"#~checksum: "), 1)
        self.assertEqual(derive.stated_checksum(out), derive.recompute_checksum(out))
        for line in out.splitlines(keepends=True):
            self.assertTrue(line.endswith(b"\r\n"), f"lost CRLF: {line!r}")
        self.assertIn(b"'2.0'\r\n", out)

    def test_block_taxon_value_mentioning_uri_is_not_a_false_positive(self):
        data = self._minimal([b"#~taxon:", b"#~  name: Synthetic example",
                              b"#~  note: see uri: docs elsewhere"])
        out, _, changes = derive.derive_candidate(data, checksum_outcome="verify")
        self.assertIn(b"#~  uri: https://identifiers.org/taxonomy:32630", out)
        self.assertEqual(derive.stated_checksum(out), derive.recompute_checksum(out))

    def test_trailing_text_on_identity_lines_refuses_instead_of_dropping(self):
        data = self._minimal([b'#~taxon: {"name":"Synthetic example"}'])
        with_trailing = data.replace(
            b"#~schema: https://w3id.org/fair-bioheaders/fhgff3/v0.5.0\n",
            b"#~schema: https://w3id.org/fair-bioheaders/fhgff3/v0.5.0 # note\n")
        with self.assertRaises(derive.DerivationError):
            derive.derive_candidate(with_trailing, checksum_outcome="verify")

    def test_derivation_refusal_exits_two_with_a_refused_report(self):
        import unittest.mock as mock
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "report.json"
            argv = [str(RUNNER), "--offline", "--report-json", str(report)]
            with mock.patch.object(sys, "argv", argv), \
                    mock.patch.object(runner, "rebuild_cases",
                                      side_effect=runner.DerivationError("boom")):
                with self.assertRaises(SystemExit) as caught:
                    runner.entrypoint()
            self.assertEqual(caught.exception.code, 2)
            recorded = json.loads(report.read_text())
            self.assertEqual(recorded["status"], "refused")
            self.assertIn("boom", recorded["reason"])


adapter = _load("fhgm_integrate_checker", CANDIDATE / "integrate_checker.py")


class TestIntegrationAdapter(unittest.TestCase):
    """The #49 integration harness: contract discipline and fail-closed guards.

    The full self-test against the current 0.1 checker runs in CI and locally
    (it needs the toolkit and the registered v0.5.0 bytes); the refusal paths
    here are stdlib-only.
    """

    def test_unpinned_contract_refuses_integration(self):
        import tempfile as _tempfile
        with _tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "contract.json"
            unpinned = json.loads((CANDIDATE / "integration_contract.json").read_text())
            unpinned["pinnedCheckerRevision"] = None
            path.write_text(json.dumps(unpinned))
            with self.assertRaises(adapter.IntegrationFailure) as caught:
                adapter.load_contract(path)
            self.assertIn("pinnedCheckerRevision", str(caught.exception))

    def test_contract_cannot_grant_itself_the_self_test_override(self):
        contract = adapter.load_contract()
        contract["allowUnpinned"] = True
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "contract.json"
            path.write_text(json.dumps(contract))
            with self.assertRaises(adapter.IntegrationFailure):
                adapter.verify_checker_pin(path, adapter.load_contract(path))

    def test_pinned_contract_with_mismatched_checker_digest_refuses(self):
        contract = json.loads((CANDIDATE / "integration_contract.json").read_text())
        contract["pinnedCheckerRevision"] = {"repository": "r", "commit": "0" * 40,
                                            "file": "x.py", "sha256": "1" * 64}
        # allow_unpinned stays false, so the pin is enforced
        import tempfile as _tempfile
        with _tempfile.TemporaryDirectory() as directory:
            checker = Path(directory) / "checker.py"
            checker.write_text("print('hi')\n")
            with self.assertRaises(adapter.IntegrationFailure) as caught:
                adapter.verify_checker_pin(checker, contract)
            self.assertIn("digest", str(caught.exception))

    def test_mismatched_checker_exit_code_counts_as_a_problem(self):
        contract = {"exitCodes": {"pass": 0, "reject": 1, "refused": 2}}
        expected = {"model": "reject", "reasonContains": "x"}
        problems, _ = adapter.compare_case(
            {"id": "t"}, expected, 0, "x", {"fullModel": {"status": "reject"}}, contract)
        self.assertTrue(any("exit code 0" in p for p in problems))

    def test_blocked_prerequisite_requires_reject_exit(self):
        contract = adapter.load_contract()
        expected = {"model": "not-run", "reasonContains": "invalid predecessor"}
        receipt = {"fullModel": {"status": "not-run"}, "reason": "invalid predecessor"}

        def compare(code):
            return adapter.compare_case({"id": "blocked"}, expected, code, "", receipt, contract)

        problems, actual = compare(1)
        self.assertEqual(problems, [])
        self.assertEqual(actual["model"], "not-run")
        problems, actual = compare(2)
        self.assertTrue(problems)
        self.assertEqual(actual["model"], "refused")
        problems, _ = compare(0)
        self.assertTrue(any("exit code 0" in p for p in problems))

    def test_relative_inputs_survive_checker_working_directory_change(self):
        # Execute a pinned stand-in through the actual per-case subprocess,
        # with inputs relative to the caller and a different child cwd.
        with tempfile.TemporaryDirectory() as directory:
            original_cwd = Path.cwd()
            try:
                os.chdir(directory)
                checker = Path("checker.py")
                checker.write_text(
                    "import argparse, json\n"
                    "from pathlib import Path\n"
                    "p = argparse.ArgumentParser()\n"
                    "p.add_argument('--base-schema', action='append')\n"
                    "p.add_argument('--report-json')\n"
                    "p.add_argument('carrier')\n"
                    "a = p.parse_args()\n"
                    "assert Path.cwd() != Path(__file__).resolve().parent\n"
                    "assert [Path(x).read_text() for x in a.base_schema] == ['old', 'new', 'candidate']\n"
                    "assert Path(a.carrier).read_bytes() == b'fixture'\n"
                    "Path(a.report_json).write_text(json.dumps({'fullModel': {'status': 'pass'}, "
                    "'snapshots': [{'rules': {'K6': {'status': 'not-run'}}}]}))\n"
                )
                bases = [Path("v050.json"), Path("v060.json")]
                candidate = Path("candidate.json")
                for path, value in zip(bases + [candidate], ("old", "new", "candidate")):
                    path.write_text(value)
                contract = {
                    "pinnedCheckerRevision": {"sha256": adapter.sha256(checker.read_bytes())},
                    "invocation": ["{python}", "{checker}"],
                    "candidateAdmission": {}, "bases": {"flag": "--base-schema"},
                    "predecessors": {"flag": "--predecessor"},
                    "report": {"flag": "--report-json"},
                    "exitCodes": {"pass": 0, "reject": 1, "refused": 2},
                }
                cases = [{"id": "relative", "kind": "test", "bytes": b"fixture",
                          "integratedExpectation": {"model": "pass"}}]
                results, problems, identity = adapter.run_integrated_cases(
                    cases, checker, contract, bases, candidate)
                self.assertFalse(problems, problems)
                self.assertTrue(results[0]["matched"])
                self.assertEqual(identity["checkerSha256"],
                                 contract["pinnedCheckerRevision"]["sha256"])
            finally:
                os.chdir(original_cwd)

    def test_self_test_validates_the_contract_through_the_loader(self):
        contract = adapter.load_contract(CANDIDATE / "integration_contract.json",
                                        allow_unpinned=True)
        self.assertEqual(contract["contractVersion"], 2)
        self.assertIn("invocation", contract)
        self.assertIsNotNone(contract["pinnedCheckerRevision"])

    def test_incomplete_contract_refuses(self):
        import tempfile as _tempfile
        with _tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "contract.json"
            path.write_text(json.dumps({"contractVersion": 1}))
            with self.assertRaises(adapter.IntegrationFailure):
                adapter.load_contract(path)

    def test_command_renders_placeholders_and_flags(self):
        contract = {
            "invocation": ["python3", "{checker}"],
            "candidateAdmission": {"flag": "--allow-candidate-bases", "boolean": True},
            "bases": {"flag": "--base-schema"},
            "predecessors": {"flag": "--predecessor"},
            "report": {"flag": "--report-json"},
            "carrier": {"positional": True},
            "exitCodes": {"pass": 0, "reject": 1, "refused": 2},
            "evidence": {},
        }
        command = adapter.build_command(
            contract, Path("/x/checker.py"), [Path("/b/v050.json"), Path("/b/v060.json")],
            Path("/c/candidate.json"), [Path("/p/pred0.gff3")], Path("/r/receipt.json"),
            Path("/c/carrier.gff3"))
        self.assertEqual(command[:2], ["python3", "/x/checker.py"])
        self.assertIn("--allow-candidate-bases", command)
        self.assertEqual(command.count("--base-schema"), 3)  # 2 released + candidate
        self.assertEqual(command.count("--predecessor"), 1)
        self.assertEqual(command[-1], "/c/carrier.gff3")

    def test_empty_cases_and_missing_checker_refuse(self):
        contract = {"allowUnpinned": True, "pinnedCheckerRevision": None,
                    "invocation": ["python3", "{checker}"],
                    "candidateAdmission": {}, "bases": {"flag": "--base-schema"},
                    "predecessors": {"flag": "--predecessor"}, "report": {"flag": "--report-json"},
                    "carrier": {"positional": True},
                    "exitCodes": {"pass": 0, "reject": 1, "refused": 2}, "evidence": {}}
        with self.assertRaises(adapter.IntegrationFailure) as caught:
            adapter.run_integrated_cases([], Path("x"), contract, [], None)
        self.assertIn("empty suite", str(caught.exception))
        with self.assertRaises(adapter.IntegrationFailure) as caught:
            adapter.run_integrated_cases([{"id": "x"}], Path("/nonexistent/checker.py"),
                                         contract, [], None)
        self.assertIn("no checker", str(caught.exception))


class TestRunnerModes(unittest.TestCase):
    def test_offline_run_exits_zero(self):
        result = subprocess.run([sys.executable, str(RUNNER), "--offline"],
                                capture_output=True, text=True, cwd=str(CANDIDATE))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("guards refused as recorded", result.stdout)

    def test_full_run_without_candidate_bytes_refuses(self):
        result = subprocess.run([sys.executable, str(RUNNER)],
                                capture_output=True, text=True, cwd=str(CANDIDATE))
        self.assertEqual(result.returncode, 2)
        self.assertIn("--candidate-schema", result.stdout + result.stderr)

    @unittest.skipUnless(importlib.util.find_spec("bioheaders"),
                         "the builder's taxonomy harvest reads headers with the toolkit's "
                         "strict reader; the stdlib-only lanes skip it and the venv lane runs it")
    def test_builder_check_mode_confirms_the_committed_records(self):
        result = subprocess.run(
            [sys.executable, str(CANDIDATE / "make_candidate_manifest.py"), "--check"],
            capture_output=True, text=True, cwd=str(CANDIDATE))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
