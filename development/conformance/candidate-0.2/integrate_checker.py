# SPDX-License-Identifier: MPL-2.0
"""Integration adapter: the candidate lane's transport/model layers against the
reviewed #49 checker (issues #48/#50/#51, step "integrate, never duplicate").

This adapter never re-implements the checker and never derives an expectation
from its output. It invokes the checker under test exactly as the recorded
integration contract says, parses the checker's own receipt, and compares the
observation with the clause-derived ``expectedWhenIntegrated`` outcomes the
candidate manifest committed BEFORE any integration existed. A difference is a
parity gap: it fails this lane and is dispositioned on the owning issue (runner
or fixture defects are fixed here; checker defects route to #49). It never
reseals an expectation to match an observation.

In --self-test mode, the adapter machinery (invocation, receipt parsing, exit-code mapping,
comparison, fail-closed guards) is exercised against the CURRENT in-tree 0.1
checker over sealed 1.1 bytes with expectations taken from the SEALED
manifest - the 0.1 checker's own recorded lane, which the 0.2 integration must
not change. The candidate lane's transport/model layers stay NOT_RUN
blocked-prerequisite in every non-self-test run without --integrate-checker.

Fail-closed guarantees: a missing checker, an unusable contract, an empty case
list, a checker refusal on a case that is not expected to be blocked, an
unparseable receipt, or an unobservable expected outcome all fail; nothing
degrades to a skip or a pass.
"""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
CONFORMANCE = HERE.parent
sys.path.insert(0, str(HERE))
from derive_candidate import sha256, stated_checksum  # noqa: E402

CONTRACT = HERE / "integration_contract.json"


class IntegrationFailure(Exception):
    """The integrated lane could not be run as recorded."""


def load_contract(path=None, allow_unpinned=False):
    contract_path = Path(path) if path else CONTRACT
    try:
        contract = json.loads(contract_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise IntegrationFailure(f"cannot read the integration contract: {error}")
    for field in ("contractVersion", "status", "invocation", "candidateAdmission",
                  "bases", "predecessors", "report", "carrier", "exitCodes", "evidence"):
        if field not in contract:
            raise IntegrationFailure(f"integration contract lacks {field!r}")
    # Only the in-process self-test can opt out of the reviewed checker pin.
    contract["allowUnpinned"] = allow_unpinned
    pin = contract.get("pinnedCheckerRevision")
    if not contract.get("allowUnpinned"):
        if not isinstance(pin, dict) or not pin.get("sha256"):
            raise IntegrationFailure(
                "the integration contract names no pinnedCheckerRevision: pin the reviewed #49 "
                "checker revision (repository@commit + file sha256) before an integrated run; "
                "an unpinned checker is refused, never evaluated")
        # validate the pin's shape
        if not (isinstance(pin.get("sha256"), str) and len(pin["sha256"]) == 64):
            raise IntegrationFailure("pinnedCheckerRevision.sha256 must be a 64-hex digest")
    return contract


def verify_checker_pin(checker, contract):
    """Compare the supplied checker's bytes with the contract's pinned revision.

    Refuses any mismatch (and any unpinned contract used without the explicit
    allowUnpinned override). This is the guard the #49 integration depends on:
    the candidate lane must never run a checker whose identity differs from the
    reviewed pin.
    """
    if contract.get("allowUnpinned"):
        return None
    pin = contract.get("pinnedCheckerRevision")
    if not isinstance(pin, dict) or not pin.get("sha256"):
        raise IntegrationFailure("the integration contract names no pinnedCheckerRevision")
    checker = Path(checker)
    if not checker.is_file():
        raise IntegrationFailure(f"no checker at {checker}")
    actual = sha256(checker.read_bytes())
    if actual != pin["sha256"]:
        raise IntegrationFailure(
            f"checker digest {actual} != pinned {pin['sha256']} "
            f"(revision {pin.get('commit', '?')}): refusing to run a checker whose bytes "
            "differ from the reviewed #49 pin")
    return actual


def build_command(contract, checker, bases, candidate_schema, predecessors, report, carrier):
    """Materialize one checker invocation from the contract's placeholders."""
    # The child runs in a temporary directory, away from the caller's inputs.
    checker = Path(checker).absolute()
    if candidate_schema is not None:
        candidate_schema = Path(candidate_schema).absolute()
    substitutions = {
        "python": sys.executable,
        "checker": str(checker),
        "candidate_schema": str(candidate_schema) if candidate_schema else "",
        "report": str(report),
        "carrier": str(carrier),
    }

    def render(value):
        if isinstance(value, str):
            for key, replacement in substitutions.items():
                value = value.replace("{" + key + "}", replacement)
            return value
        if isinstance(value, list):
            return [render(item) for item in value]
        return value

    command = render(contract["invocation"])
    if not isinstance(command, list):
        raise IntegrationFailure("the contract's invocation must render to an argument list")
    command = list(command)
    admission = contract["candidateAdmission"]
    if admission.get("boolean") and admission.get("flag") and admission["flag"] not in command:
        command = command + [admission["flag"]]
    for base in bases:
        command += [contract["bases"]["flag"], str(Path(base).absolute())]
    if candidate_schema is not None:
        command += [contract["bases"]["flag"], str(candidate_schema)]
    for predecessor in predecessors:
        command += [contract["predecessors"]["flag"], str(predecessor)]
    if contract["report"].get("flag"):
        command += [contract["report"]["flag"], str(report)]
    command.append(str(carrier))
    return command


def run_checker(command, workdir, report_path):
    result = subprocess.run(command, capture_output=True, text=True, cwd=str(workdir))
    try:
        receipt = json.loads(report_path.read_text())
    except (OSError, ValueError) as error:
        raise IntegrationFailure(
            f"checker produced no usable receipt at {report_path}: {error}; "
            f"stdout/stderr: {(result.stdout + result.stderr).strip()[:400]}")
    return result.returncode, (result.stdout + result.stderr), receipt


def full_model(receipt):
    return (receipt.get("fullModel") or {}).get("status", "missing")


def k6_of_carrier(receipt):
    snapshots = receipt.get("snapshots") or []
    if not snapshots:
        return None
    return (snapshots[0].get("rules") or {}).get("K6")


def selection_lines(text):
    return [line for line in text.splitlines() if line.startswith("Base selection:")]


def compare_case(case, expected, exit_code, text, receipt, contract):
    """Compare one observation with the recorded clause-derived expectation."""
    problems = []
    codes = contract["exitCodes"]
    observed_model = full_model(receipt)
    if exit_code not in (codes["pass"], codes["reject"], codes["refused"]):
        problems.append(f"exit code {exit_code} is not a contract outcome")
    if exit_code == codes["refused"]:
        # A refusal is only acceptable where the expectation itself is a blocked
        # prerequisite; anything else is an unusable-prerequisite failure.
        if expected.get("model") != "not-run":
            problems.append(f"checker refused a case expected to be evaluated: "
                            f"{receipt.get('reason', text[:200])}")
        else:
            problems.append(f"checker refused a blocked-prerequisite case for a new reason "
                            f"(expected the lane's own NOT_RUN semantics to end at integration): "
                            f"{receipt.get('reason', '')[:200]}")
        return problems, {"exit": exit_code, "model": "refused",
                          "reason": receipt.get("reason", "")}
    wanted_model = expected.get("model")
    # A failed prerequisite exits like a rejection, but the model remains unevaluated.
    exit_outcome = "reject" if wanted_model == "not-run" else wanted_model
    if exit_outcome in ("pass", "reject") and exit_code != codes[exit_outcome]:
        problems.append(f"exit code {exit_code} != expected {wanted_model} code "
                        f"{codes[exit_outcome]}")
    if wanted_model and observed_model != wanted_model:
        problems.append(f"fullModel {observed_model!r} != expected {wanted_model!r} "
                        f"(reason: {receipt.get('reason', '')[:200]})")
    wanted_reason = expected.get("reasonContains")
    if wanted_reason:
        haystack = text + "\n" + json.dumps(receipt)
        wanted_list = wanted_reason if isinstance(wanted_reason, list) else [wanted_reason]
        # The sealed manifest quotes the pattern with single quotes while the
        # checker's jsonschema output uses double quotes (and escapes
        # backslashes). Normalise both sides so the comparison is on the rule
        # text, not on quoting dialect.
        def normalise(value):
            return value.replace("'", '"').replace("\\\\", "\\")
        normalised_haystack = normalise(haystack)
        for part in wanted_list:
            if normalise(part) not in normalised_haystack:
                problems.append(f"no output contains {part!r}")
    wanted_selection = expected.get("selectionContains")
    if wanted_selection:
        lines = selection_lines(text)
        if not any(wanted_selection in line for line in lines):
            problems.append(f"no 'Base selection:' line names the candidate bytes "
                            f"({wanted_selection}...): {lines}")
    # A pass must be an earned pass: K6 evaluated where the case cites history.
    if wanted_model == "pass":
        k6 = k6_of_carrier(receipt)
        if k6 is None or k6.get("status") not in ("pass", "not-run"):
            problems.append(f"expected pass but carrier K6 is {k6!r}")
        if (case.get("predecessorSupplies") or case.get("predecessors")) and \
                (k6 or {}).get("status") != "pass":
            problems.append(f"a history case may only pass with an earned K6 pass; got {k6!r}")
    return problems, {"exit": exit_code, "model": observed_model,
                      "k6": k6_of_carrier(receipt), "reason": receipt.get("reason", ""),
                      "selection": selection_lines(text)}


def run_integrated_cases(cases, checker, contract, bases, candidate_schema):
    """Execute every case through the checker under test; return results+problems."""
    if not cases:
        raise IntegrationFailure("the integrated lane received no cases: empty suite")
    checker = Path(checker)
    if not checker.is_file():
        raise IntegrationFailure(f"no checker at {checker}")
    checker_digest = sha256(checker.read_bytes())
    verify_checker_pin(checker, contract)
    results = []
    problems = []
    for case in cases:
        expected = case["integratedExpectation"]
        with tempfile.TemporaryDirectory() as directory:
            workdir = Path(directory)
            carrier = workdir / "carrier.fhgff3.gff3"
            carrier.write_bytes(case["bytes"])
            predecessor_paths = []
            for index, supply in enumerate(case.get("predecessorSupplies") or []):
                path = workdir / f"predecessor-{index}.fhgff3.gff3"
                path.write_bytes(supply["bytes"])
                predecessor_paths.append(path)
            report = workdir / "receipt.json"
            command = build_command(contract, checker, bases, candidate_schema,
                                    predecessor_paths, report, carrier)
            exit_code, text, receipt = run_checker(command, workdir, report)
        case_problems, actual = compare_case(case, expected, exit_code, text, receipt, contract)
        if case_problems:
            problems.extend(f"{case['id']}: {problem}" for problem in case_problems)
        results.append({"id": case["id"], "kind": case["kind"], "expected": expected,
                        "actual": actual, "matched": not case_problems})
    return results, problems, {"checker": str(checker), "checkerSha256": checker_digest,
                               "contract": contract.get("pinnedCheckerRevision")
                               or contract.get("status")}


# --- self-test: adapter machinery over the CURRENT 0.1 checker, sealed bytes --

def self_test(bases):
    """Prove the adapter end-to-end on the checker's own recorded 1.1 lane.

    Expectations come from the SEALED manifest (recorded independently long
    before this adapter existed) and the bytes are the sealed originals, so
    nothing here derives an expectation from the checker under test: it
    validates invocation, receipt parsing, exit-code mapping, the earned-pass
    K6 rule and the comparison logic. Two cases exercise both outcomes:

    * revision-resolves-supplied-history + snapshot-v1 -> model pass, K6 earned
    * stale-pointer-absent-history (no supply)        -> model reject, unresolvable
    """
    sealed = json.loads((CONFORMANCE / "manifest.json").read_text())
    by_id = {vector["id"]: vector for vector in sealed["vectors"]}
    checker = CONFORMANCE.parent / "model" / "validate_fhgm.py"
    contract = load_contract(CONTRACT, allow_unpinned=True)
    # The self-test runs the 0.1 checker (in-tree), which predates Gloria's
    # --fhgm/--allow-candidate-bases flags; override the invocation accordingly.
    contract["pinnedCheckerRevision"] = None
    contract["status"] = "self-test: in-tree checker"
    contract["invocation"] = ["{python}", "{checker}"]
    contract["candidateAdmission"]["boolean"] = False  # self-test only: the 0.1 checker is in-tree
    cases = []
    for vector_id, supply_files in (
            ("revision-resolves-supplied-history", ["../examples/model/snapshot-v1.fhgff3.gff3"]),
            ("stale-pointer-absent-history", [])):
        vector = by_id[vector_id]
        data = (CONFORMANCE / vector["file"]).read_bytes()
        supplies = []
        for rel in supply_files:
            pred = (CONFORMANCE / rel).read_bytes()
            supplies.append({"label": "sealed original", "file": rel, "sha256": sha256(pred),
                             "statedChecksum": stated_checksum(pred), "bytes": pred})
        cases.append({
            "id": f"self-test-{vector_id}", "kind": "self-test", "bytes": data,
            "predecessorSupplies": supplies,
            "integratedExpectation": {
                "model": "pass" if vector["expected"] == "valid" else "reject",
                "reasonContains": None if vector["expected"] == "valid" else vector["reason"],
            },
        })
    results, problems, identity = run_integrated_cases(
        cases, checker, contract, bases, candidate_schema=None)
    return results, problems, identity


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--self-test", action="store_true",
                        help="exercise the adapter against the current in-tree 0.1 checker "
                             "over sealed 1.1 bytes (no candidate involvement)")
    parser.add_argument("--base-schema", type=Path, action="append", default=[],
                        help="registered released bases for the self-test (v0.5.0 required)")
    parser.add_argument("--report-json", type=Path)
    args = parser.parse_args()
    if not args.self_test:
        print("integrate_checker: this adapter runs only through run_candidate.py "
              "--integrate-checker (integrated lane) or --self-test; it evaluates nothing "
              "on its own.", file=sys.stderr)
        return 2
    if not args.base_schema:
        print("integrate_checker: --self-test needs --base-schema with the registered "
              "v0.5.0 bytes", file=sys.stderr)
        return 2
    results, problems, identity = self_test(args.base_schema)
    report = {"evidenceVersion": 1, "mode": "self-test", "identity": identity,
              "status": "mismatch" if problems else "completed",
              "results": [{k: v for k, v in result.items()} for result in results]}
    if args.report_json:
        args.report_json.write_text(json.dumps(report, indent=2) + "\n")
    for result in results:
        state = "ok" if result["matched"] else "FAIL"
        print(f"{state} {result['id']}: model={result['actual']['model']} "
              f"k6={(result['actual'].get('k6') or {}).get('status')}")
    for problem in problems:
        print(f"FAIL {problem}")
    if problems:
        return 1
    print(f"self-test OK: adapter machinery verified against the 0.1 checker "
          f"(sha256 {identity['checkerSha256'][:16]}...) on the sealed lane's own recorded "
          "expectations. Candidate integration requires --integrate-checker.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except IntegrationFailure as failure:
        print(f"integrate_checker: {failure}", file=sys.stderr)
        raise SystemExit(2)
