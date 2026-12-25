# SPDX-License-Identifier: MPL-2.0
"""Deterministic derivation of FHGM 0.2 candidate-lane fixtures (issues #48/#50/#51).

Derives the FHGFF3 2.0 candidate form of a sealed 1.1/1.2 vector by bytes alone,
following the twin approach of ``run_conformance.py`` (matrix lane) without
modifying it or any sealed fixture. Exactly four things may change, each one
guarded so a partial rewrite raises instead of passing silently:

1. the ``#~schema`` line moves to the candidate v1.0.0 citation - unless the
   vector's whole defect IS its citation (raw main), which is preserved so the
   case still fails at selection (B1) instead of collapsing into a base reject;
2. the ``#~schemaVersion`` line moves to ``2.0`` in the source's quoting style;
3. ``taxon`` gains the documented synthetic-control URI when (and only when) it
   lacks one AND its name is the sealed suites' explicit synthetic label. A
   real-named taxon without a URI refuses derivation: this module never
   fabricates a biological assignment (NCBI taxid 32630 is the taxonomy entry
   literally named "synthetic construct", verified 2026-12-24 against the NCBI
   datasets API; see provenance.json);
4. the ``#~checksum`` line follows: recomputed over the covered bytes, or
   preserved verbatim when the sealed record says ``stale`` so a tampered vector
   stays a stale-checksum case.

A file declaring FHGFF3 1.0 is evaluated as committed (its stated identity is
the defect), exactly like the matrix lane's ``as-committed-1-0`` method.

Further derivation parameters exist only for the #51 history controls:

* ``relinks`` rewrites predecessor pointers' ``annotationChecksum`` values from
  verified ledger mappings (oldest-first chains: each predecessor is converted
  before its successor relinks to it). A mapping whose source value occurs in
  the checksum line, or not exactly once among the remaining lines, refuses:
  relinking never edits a file's own identity and never guesses between two
  pointers;
* ``replace_values`` performs one guarded whole-value substitution (used by the
  labelled wrong-assembly control, which must move every copy of the value so
  the control predecessor stays internally consistent);
* ``tamper_converted`` is a separate post-conversion step: it inserts one
  payload comment line into an already-derived file whose stated checksum
  verified BEFORE the insert, so the stated checksum no longer covers the
  bytes: a predecessor-integrity failure, which blocks the carrier's K6
  prerequisite instead of earning a rejection.

Feature rows, records, pointers (except explicit relinks) and every other byte
are never touched.
"""

import base64
import hashlib
import re

CHECKSUM_PREFIX = b"#~checksum: "
SCHEMA_PREFIX = b"#~schema: "
VERSION_PREFIX = b"#~schemaVersion: "
TAXON_PREFIX = b"#~taxon:"
TAMPER_LINE = b"# candidate-lane tamper control: bytes changed after conversion\n"

# The candidate identity pinned in provenance.json (Specification PR #331 head
# 7f7c3954, fhgff3.json $id). Derivation writes this citation verbatim.
CANDIDATE_CITATION = "https://w3id.org/fair-bioheaders/fhgff3/v1.0.0"
CANDIDATE_VERSION = "2.0"

# Documented synthetic-control taxonomy identifier: NCBI taxid 32630,
# scientific name "synthetic construct" (verified live 2026-12-24, NCBI
# datasets v2 API; receipt in provenance.json). Added ONLY to fixtures whose
# taxon name is the sealed suites' explicit synthetic label.
SYNTHETIC_TAXON_URI = "https://identifiers.org/taxonomy:32630"
SYNTHETIC_TAXON_NAMES = frozenset({"Synthetic example"})


# Labelled synthetic control values (wrong-assembly control). Both are
# explicitly synthetic: no real assembly is named or implied.
CONTROL_ACCESSION_OLD = "SYNTHETIC_ASSEMBLY.1"
CONTROL_ACCESSION_NEW = "SYNTHETIC_ASSEMBLY.2"


class DerivationError(ValueError):
    """A derivation guard fired; no bytes were produced."""


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def covered_bytes(data):
    """Every byte except the root checksum line and its terminator (R3).

    Same second-implementation semantics as run_conformance.py; deliberately
    re-stated here so the candidate lane does not import the sealed runner's
    module state (its digests are verified against it separately).
    """
    return b"".join(
        line for line in data.splitlines(keepends=True)
        if not line.startswith(CHECKSUM_PREFIX)
    )


def recompute_checksum(data):
    return base64.b64encode(hashlib.new("sha512_256", covered_bytes(data)).digest()).decode()


def stated_checksum(data):
    for line in data.splitlines():
        if line.startswith(CHECKSUM_PREFIX):
            return line[len(CHECKSUM_PREFIX):].decode()
    return None


def stated_schema_version(data):
    for line in data.splitlines():
        if line.startswith(VERSION_PREFIX):
            value = line[len(VERSION_PREFIX):].strip().strip(b"\"'")
            return value.decode()
    return None


def _single_line_index(lines, prefix, what):
    found = [i for i, line in enumerate(lines) if line.startswith(prefix)]
    if len(found) != 1:
        raise DerivationError(
            f"candidate derivation needs exactly one {what} line; found {len(found)}")
    return found[0]


def _split_terminator(line):
    """(content, terminator) so every rewrite preserves the source's line ending."""
    stripped = line.rstrip(b"\r\n")
    return stripped, line[len(stripped):]


def _quote_style(value_bytes):
    quote = value_bytes[:1] if value_bytes[:1] in (b'"', b"'") else b""
    if quote and not value_bytes.rstrip(b"\r\n").endswith(quote):
        raise DerivationError(
            f"unbalanced quoting on an identity line: {value_bytes.decode().strip()!r}")
    return quote


def _identity_value(line, prefix, what):
    """The exact value of an identity line, refusing trailing text.

    Returns (value, quote, terminator). A quoted value must end at its closing
    quote; an unquoted value must contain no whitespace, so a line carrying a
    trailing comment or padding refuses instead of silently dropping it.
    """
    content, terminator = _split_terminator(line)
    value = content[len(prefix):]
    quote = _quote_style(value)
    if quote:
        inner = value[len(quote):-len(quote)]
        if quote in inner:
            raise DerivationError(f"trailing text after the quoted value on {what}: "
                                  f"{content.decode().strip()!r}")
    elif re.search(rb"\s", value):
        raise DerivationError(f"trailing text on the unquoted {what} line: "
                              f"{content.decode().strip()!r}")
    return value, quote, terminator


def apply_taxon_uri_policy(lines, documented_taxon_uris=None):
    """Give a URI-less taxon its documented identifier.

    Returns (lines, added_uri, policy). Two policies, both evidence-bound:

    * the sealed suites' explicit synthetic label receives the documented
      synthetic-control URI (NCBI taxid 32630, "synthetic construct");
    * a real organism name receives the identifier the sealed real-data
      fixtures themselves document for that exact name (harvested by the
      builder, one uri per name or refusal) - completing an assignment the
      fixture already makes, never making a new one.

    A taxon that already has a URI is left untouched; any other name without a
    URI refuses: this module never fabricates a biological assignment. Flow
    mappings gain the key before the closing brace; block mappings gain a
    ``#~  uri:`` line after the block.
    """
    documented_taxon_uris = documented_taxon_uris or {}
    idx = _single_line_index(lines, TAXON_PREFIX, "#~taxon")
    line = lines[idx]
    rest = line.rstrip(b"\r\n")[len(TAXON_PREFIX):].strip()

    def resolve(name):
        if name in SYNTHETIC_TAXON_NAMES:
            return SYNTHETIC_TAXON_URI, "synthetic-control-32630"
        if name in documented_taxon_uris:
            return documented_taxon_uris[name], "documented-repo-evidence"
        raise DerivationError(
            f"taxon name {name!r} is neither the documented synthetic label nor an organism "
            "the sealed fixtures document an identifier for; refusing to add a URI (no "
            "fabricated biological assignments)")

    if rest == b"":
        # Block form: `#~taxon:` followed by `#~  key: value` lines.
        end = idx + 1
        block = []
        while end < len(lines) and lines[end].startswith(b"#~  "):
            block.append(lines[end])
            end += 1
        text = b"".join(block).decode()
        if re.search(r"^#~  uri:", text, re.M):
            return lines, None, "uri-present"
        match = re.search(r"^#~  name:\s*(.+)$", text, re.M)
        if not match:
            raise DerivationError("block-form taxon without a name line: refusing to derive")
        name = match.group(1).strip().strip("\"'")
        uri, policy = resolve(name)
        _, terminator = _split_terminator(block[-1]) if block else (None, b"\n")
        lines = list(lines)
        lines.insert(end, b"#~  uri: " + uri.encode() + (terminator or b"\n"))
        return lines, uri, policy
    # Flow form: `#~taxon: {"name":"Synthetic example"}` on one line.
    if not (rest.startswith(b"{") and rest.endswith(b"}")):
        raise DerivationError(f"unrecognised taxon line form: {line.decode().strip()!r}")
    mapping = rest[1:-1]
    if re.search(rb'"uri"\s*:', mapping):
        return lines, None, "uri-present"
    name_match = re.search(rb'"name"\s*:\s*"([^"]*)"', mapping)
    if not name_match:
        raise DerivationError(f"flow taxon without a double-quoted name: {line.decode().strip()!r}")
    name = name_match.group(1).decode()
    uri, policy = resolve(name)
    _, terminator = _split_terminator(line)
    new_mapping = b"{" + mapping.rstrip() + b',"uri":"' + uri.encode() + b'"}'
    lines = list(lines)
    lines[idx] = TAXON_PREFIX + b" " + new_mapping + terminator
    return lines, uri, policy


def apply_relinks(lines, relinks):
    """Rewrite predecessor pointers' annotationChecksum values from the ledger.

    Each mapping's source value must occur exactly once OUTSIDE the checksum
    line and never inside it, so a relink cannot edit the file's own identity
    or guess between two pointers citing one checksum.
    """
    for mapping in relinks:
        old = mapping["from"].encode()
        new = mapping["to"].encode()
        outside = sum(line.count(old) for line in lines if not line.startswith(CHECKSUM_PREFIX))
        inside = sum(line.count(old) for line in lines if line.startswith(CHECKSUM_PREFIX))
        if inside:
            raise DerivationError(
                f"relink source {mapping['from']!r} occurs in the checksum line: refusing to "
                "relink a file's own identity")
        if outside != 1:
            raise DerivationError(
                f"relink expects exactly one pointer occurrence of {mapping['from']!r}; "
                f"found {outside}")
        lines = [line if line.startswith(CHECKSUM_PREFIX) else line.replace(old, new)
                 for line in lines]
    return lines


def apply_replacements(lines, replacements):
    """Guarded whole-value substitutions for labelled synthetic controls.

    Each (old, new) pair must occur at least once and only outside the checksum
    line; every occurrence moves so the derived control stays internally
    consistent (its records keep matching its own header).
    """
    for old_value, new_value, minimum in replacements:
        old = old_value.encode()
        new = new_value.encode()
        inside = sum(line.count(old) for line in lines if line.startswith(CHECKSUM_PREFIX))
        if inside:
            raise DerivationError(
                f"replacement source {old_value!r} occurs in the checksum line")
        count = sum(line.count(old) for line in lines)
        if count < minimum:
            raise DerivationError(
                f"replacement expects at least {minimum} occurrence(s) of {old_value!r}; "
                f"found {count}")
        lines = [line if line.startswith(CHECKSUM_PREFIX) else line.replace(old, new)
                 for line in lines]
    return lines


def tamper_payload_comment(lines):
    """Insert one comment line before the first feature row (post-conversion).

    The inserted line takes the terminator of the line it precedes, so a CRLF
    file is not given a mixed-ending line.
    """
    for i, line in enumerate(lines):
        if not line.startswith(b"#"):
            _, terminator = _split_terminator(line)
            content, _ = _split_terminator(TAMPER_LINE)
            lines = list(lines)
            lines.insert(i, content + (terminator or b"\n"))
            return lines
    raise DerivationError("no feature payload found to tamper")


def tamper_converted(data):
    """Tamper an already-derived file: one inserted comment line, digest kept.

    Guards that the input's stated checksum verified BEFORE the insert (a
    tamper control must start from a valid converted file), then inserts the
    comment so the stated checksum becomes deliberately stale. Returns the
    tampered bytes.
    """
    stated = stated_checksum(data)
    if stated is None:
        raise DerivationError("tamper control needs a file with a checksum line")
    if stated != recompute_checksum(data):
        raise DerivationError(
            "tamper control requires a converted file whose checksum verifies first")
    return b"".join(tamper_payload_comment(data.splitlines(keepends=True)))


def derive_candidate(data, *, checksum_outcome, keep_citation=False, add_taxon_uri=True,
                     taxon_uri_override=None, relinks=(), replacements=(),
                     documented_taxon_uris=None):
    """Derive the candidate-lane form of one sealed vector's exact bytes.

    Returns (derived_bytes, method, changes) where changes lists every applied
    edit for the manifest record. Raises DerivationError on any guard.
    """
    changes = []
    version = stated_schema_version(data)
    if version == "1.0":
        if keep_citation or relinks or replacements or taxon_uri_override is not None:
            raise DerivationError("a 1.0 file is evaluated as committed; no variant edits apply")
        return data, "as-committed-1-0", changes
    lines = data.splitlines(keepends=True)
    schema_at = _single_line_index(lines, SCHEMA_PREFIX, "#~schema")
    version_at = _single_line_index(lines, VERSION_PREFIX, "#~schemaVersion")
    checksum_at = _single_line_index(lines, CHECKSUM_PREFIX, "#~checksum")

    method = "citation-preserved" if keep_citation else "candidate-rewrite"
    if not keep_citation:
        _, quote, terminator = _identity_value(lines[schema_at], SCHEMA_PREFIX, "#~schema")
        lines[schema_at] = (SCHEMA_PREFIX + quote + CANDIDATE_CITATION.encode() + quote
                            + terminator)
        changes.append(f"schema citation -> {CANDIDATE_CITATION}")
    else:
        changes.append("schema citation preserved (the citation is the defect)")

    old_version_line = lines[version_at]
    new_version_line = re.sub(rb"(?<=['\"])(?:1\.1|1\.2)(?=['\"])", b"2.0", old_version_line)
    if new_version_line == old_version_line:
        _, vquote, vterm = _identity_value(old_version_line, VERSION_PREFIX, "#~schemaVersion")
        new_version_line = VERSION_PREFIX + vquote + CANDIDATE_VERSION.encode() + vquote + vterm
    if new_version_line == old_version_line:
        raise DerivationError("schemaVersion line did not move to 2.0")
    lines[version_at] = new_version_line
    changes.append("schemaVersion -> 2.0")

    if taxon_uri_override is not None:
        idx = _single_line_index(lines, TAXON_PREFIX, "#~taxon")
        rest = lines[idx].rstrip(b"\r\n")[len(TAXON_PREFIX):].strip()
        if not (rest.startswith(b"{") and rest.endswith(b"}")):
            raise DerivationError("taxon_uri_override supports flow-form taxon lines only")
        mapping = rest[1:-1]
        if re.search(rb'"uri"\s*:', mapping):
            mapping = re.sub(rb'"uri"\s*:\s*"[^"]*"',
                             b'"uri":"' + taxon_uri_override.encode() + b'"', mapping)
        else:
            mapping = mapping.rstrip() + b',"uri":"' + taxon_uri_override.encode() + b'"'
        _, terminator = _split_terminator(lines[idx])
        lines[idx] = TAXON_PREFIX + b" {" + mapping + b"}" + terminator
        changes.append(f"taxon.uri := {taxon_uri_override!r} (control value)")
    elif add_taxon_uri:
        lines, uri, policy = apply_taxon_uri_policy(lines, documented_taxon_uris)
        if uri:
            note = ("documented synthetic control, NCBI 'synthetic construct'"
                    if policy == "synthetic-control-32630" else
                    "identifier documented by the sealed real-data fixtures for this exact "
                    "organism name")
            changes.append(f"taxon.uri added: {uri} ({note})")

    if relinks:
        lines = apply_relinks(lines, relinks)
        for mapping in relinks:
            changes.append(f"predecessor pointer relinked {mapping['from'][:12]}... -> "
                           f"{mapping['to'][:12]}... (ledger-verified)")

    if replacements:
        lines = apply_replacements(lines, replacements)
        for old_value, new_value, _ in replacements:
            changes.append(f"control substitution {old_value!r} -> {new_value!r} (labelled "
                           "synthetic control, every occurrence outside the checksum line)")

    if b"".join(lines) == data:
        raise DerivationError("candidate rewrite changed no bytes; refusing a vacuous twin")

    if checksum_outcome == "stale":
        changes.append("stated checksum preserved verbatim (sealed stale case)")
    elif checksum_outcome == "verify":
        # Re-locate the checksum line AFTER every edit: a block-form taxon
        # insertion shifts line indices, and a stale index would write the
        # digest over the wrong line.
        checksum_at = _single_line_index(lines, CHECKSUM_PREFIX, "#~checksum")
        _, terminator = _split_terminator(lines[checksum_at])
        body = b"".join(line for t, line in enumerate(lines) if t != checksum_at)
        digest = base64.b64encode(hashlib.new("sha512_256", body).digest()).decode()
        lines[checksum_at] = CHECKSUM_PREFIX + digest.encode() + terminator
        changes.append("checksum recomputed over the derived bytes")
    else:
        raise DerivationError(f"unknown recorded checksum outcome {checksum_outcome!r}")

    return b"".join(lines), method, changes
