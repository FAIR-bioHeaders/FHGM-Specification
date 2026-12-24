# FHGM 0.2 candidate lane — FHGFF3 2.0 carrier comparison (development evidence)

Issues: [FHGM-Specification #48](https://github.com/FAIR-bioHeaders/FHGM-Specification/issues/48)
(programme), [#50](https://github.com/FAIR-bioHeaders/FHGM-Specification/issues/50) (92-case
matrix and taxonomy controls), [#51](https://github.com/FAIR-bioHeaders/FHGM-Specification/issues/51)
(mixed-carrier K6 history and relinking). Checker and contract: [#49](https://github.com/FAIR-bioHeaders/FHGM-Specification/issues/49) (separate owner).

**Status.** Draft development evidence. FHGM has no released contract, no schemaVersion, no
schema URL and no registry row, and selection rule V7 keeps it that way. This lane publishes,
adopts and claims nothing, registers no base schema, enables no consumer and performs no
migration. The FHGFF3 2.0 bytes it compares against are the pinned **draft candidate** from
Specification PR #331, not a release. The sealed 1.1 lane (`../manifest.json`) and the 1.2
matrix lane (`../base_matrix.json`) keep their bytes, expectations and evidence trails
untouched; nothing under `../vectors/`, `../fixtures` or `../../model/` is modified by this
lane, and production migration remains refused.

## Pinned inputs

| Input | Identity |
| --- | --- |
| Candidate FHGFF3 2.0 schema | Specification PR #331 head `7f7c395479a8e99462087ef645328cdbaf2acebf` (branch `016-next-major-contracts`), `fhgff3.json`, SHA-256 `976d195f302dc9acaf86335106a58681c699afd6aa7b0528ce64b2f6f1a7a052`, git blob `de3523a0c6bf047c9c78d699dc3175eca12da851` |
| Sealed suite | `../manifest.json` + `../base_matrix.json` + vector bytes at this repository's baseline `c71a9b533c780cb131986256a004883f1768e916`, digest-pinned in `provenance.json` and re-verified on every run |
| Released bases (for the unchanged-predecessor supplies) | FHGFF3 v0.5.0 `20ce320f…` and v0.6.0 `1942be4c…` exactly as registered in `../../model/base-schemas.json` |

Retrieval for the candidate bytes (both cmp-verified byte-identical, 2026-12-24):

```sh
git -C /path/to/FAIR-bioHeaders-Specification fetch origin pull/331/head
git -C /path/to/FAIR-bioHeaders-Specification show 7f7c395479a8e99462087ef645328cdbaf2acebf:fhgff3.json > /tmp/fhgff3-candidate-2.0.json
# or
curl -sfL 'https://raw.githubusercontent.com/FAIR-bioHeaders/FAIR-bioHeaders-Specification/7f7c395479a8e99462087ef645328cdbaf2acebf/fhgff3.json' -o /tmp/fhgff3-candidate-2.0.json
shasum -a 256 /tmp/fhgff3-candidate-2.0.json   # must equal 976d195f...a052
```

## Layers, kept separate

| Layer | Owner | State in this lane |
| --- | --- | --- |
| `base` | this runner | the pinned candidate 2.0 bytes alone, over the header read by the toolkit's strict reader — this lane's own release, exactly as the sealed lane's base layer is v0.5.0 alone and the matrix lane's is v0.6.0 alone |
| `integrity` | this runner | file-bound SHA-512/256 recomputed over the covered bytes: `verify` or `stale`, the sealed semantics |
| `gff3` | this runner (external tool) | `gff3-validate --no-header`; required in full mode — an expected layer must never silently skip |
| `transport` (K1) | the #49 checker | **NOT_RUN, blocked prerequisite**: the reviewed 0.2 overlay/registration has not landed; `expectedWhenIntegrated` records the clause-derived outcome |
| `model` (selection/B1, K2–K6, fullModel) | the #49 checker | **NOT_RUN, blocked prerequisite**, same discipline; legitimate NOT_RUN states are preserved, never read as pass or reject |

Expectations are clause-derived **before** any run — from the candidate schema text, the
sealed manifest's own recorded expectations, the published K1–K6 rule text and the #48
history policy — and never from the checker under test. Observed outcomes are compared
against them; a difference is investigated and dispositioned, not silently resealed.

## Derivation (the twin approach, reused)

`derive_candidate.py` derives each case's bytes from the sealed source bytes, deterministically
and guarded (any partial rewrite raises):

* `candidate-rewrite` — citation → `https://w3id.org/fair-bioheaders/fhgff3/v1.0.0`,
  `schemaVersion` → `2.0` (source quoting style preserved), `taxon.uri` supplied per the
  taxonomy policy below, checksum recomputed — except where the sealed record says `stale`,
  where the stated digest is preserved so the vector stays a stale-checksum case;
* `citation-preserved` — the same, but the citation stays: `carrier-cites-raw-main`'s defect
  IS its citation, so it must fail at selection (B1), not collapse into a base reject
  (matrix-lane precedent);
* `as-committed-1-0` — a file declaring FHGFF3 1.0 is evaluated as committed (its stated
  identity is the defect), exactly like the matrix lane;
* `relinks` — #51 only: predecessor pointers' `annotationChecksum` values rewritten from the
  verified `relink_ledger.json`, oldest-first, checksum recomputed after the rewrite. A
  mapping whose source occurs in the file's own checksum line, or not exactly once elsewhere,
  refuses;
* `replacements` — labelled wrong-assembly control only (every occurrence outside the
  checksum line moves, so the control predecessor stays internally consistent);
* `tamper_converted` — post-conversion insertion of one payload comment into a file whose
  checksum verified first, producing a predecessor whose stated digest is stale: a blocked
  K6 prerequisite, distinct from an earned rejection.

Feature rows, records, pointers (except explicit relinks) and every other byte are never
touched. The runner re-derives all 114 cases from the sealed bytes on **every** run and
compares every recorded digest — a stale record or a moved sealed byte fails the lane.

## Taxonomy policy (no fabricated assignments)

* Real-data fixtures keep their documented identifiers untouched: the sealed dmel4 vectors
  state NCBI taxid 7227 (*Drosophila melanogaster*), the S6K fixture 7217 (*Drosophila
  ananassae*).
* `noncoding-root-gene` names *Drosophila melanogaster* and binds the same GCF_000001215.4
  assembly as the dmel4 fixtures but states no URI. It receives the identifier **the sealed
  fixtures themselves document for that exact name** (harvested from the sealed bytes, one
  URI per name or refusal) — completing an assignment the fixture already makes, not a new one.
* Every other URI-less fixture states the sealed suites' explicit synthetic label
  (`"Synthetic example"`) and receives the documented **synthetic control** identifier: NCBI
  taxid 32630, scientific name "synthetic construct" — the taxonomy entry reserved for
  artificial sequences, verified live 2026-12-24 against the NCBI datasets v2 API (receipt in
  `provenance.json`). Deriving a URI for any other real name refuses.
* Two taxonomy controls exercise the new requirement directly: `control-missing-taxon-uri`
  (requirement preserved, base rejects `'uri' is a required property`) and
  `control-invalid-taxon-uri` (`https://example.invalid/taxonomy:0000`, a reserved-host shape
  control, base rejects on the identifier pattern).

## Accounting for all 92 sealed vectors

`candidate_manifest.json` carries every sealed vector exactly once (92/92; 24 valid,
68 invalid): 89 `candidate-rewrite`, 1 `citation-preserved`, 2 `as-committed-1-0`. Each entry
records applicability, source digest, derivation and its change list, twin digest, taxonomy
treatment, expected `base`/`integrity`/`gff3` outcomes with the clause each rests on, the
sealed expectation it carries, and `expectedWhenIntegrated` — the transport/model/K outcome
the #49 integration must reproduce or explicitly disposition. There are no exclusions and no
unaccounted vectors.

Expected base outcomes: 90 accept (every carried defect except the two 1.0 identities lives
in a layer below the base schema — a base accept on a negative is expected and recorded as
such), 2 reject (the as-committed 1.0 pair: schemaVersion enum plus the URI requirement).

## #51 history section

The eight positive cases with predecessor pointers (`contract-rich-revision-chain`,
`dmel-snapshot-v2-resolved`, `gap-pointer-without-recorded-successor`,
`history-with-unresolved-own-pointer`, `revision-resolves-supplied-history`,
`changed-file-local-feature-id`, `opaque-version-b-successor`, `opaque-version-a-reused`)
each gain two variants, and the carried entry itself is the third:

1. **carried (mixed-carrier, unchanged original predecessor)** — the 2.0 successor twin cites
   the original predecessor's stated checksum and the sealed original file is supplied
   unchanged: the #48 policy case (a 2.0 successor may cite an unchanged older predecessor,
   subject to exact identity and the existing K6 checks; each file judged by its own cited
   base). Expected when integrated: model pass, K6 resolvable.
2. **`-stale-converted`** — the twin keeps its original pointer while only the *converted*
   predecessor is supplied. The converted file states a recomputed checksum, so the pointer
   matches no supplied snapshot: an **earned K6 rejection** (`was not supplied`), executing
   the identity finding the read-only projection recorded.
3. **`-relinked`** — explicit ledger-backed relinking: the pointer moves to the converted
   predecessor's verified new identity, oldest-first, checksum recomputed after the rewrite.
   Expected when integrated: model pass, K6 resolvable. Resolution identifies a predecessor;
   it makes no curator decision.

Plus:

* `opaque-chain-three-snapshots-relinked` — the worked multi-snapshot example (A initial →
  B successor → A-reused), converted and relinked strictly oldest-first with every identity
  verified at its step before the next consumes it (step 3 relinks to step 2's **relinked**
  checksum, not its plain conversion), with two runnable carrier checks;
* `history-tampered-converted-predecessor` — a converted predecessor tampered after
  conversion: its own integrity fails, so the carrier's K6 is **blocked (fullModel not-run)**,
  explicitly distinguished from an earned rejection;
* `history-wrong-assembly-converted` — a labelled synthetic wrong-assembly control predecessor
  (internally consistent, valid on its own) that the relinked pointer resolves by checksum,
  model ID and version, then K6 rejects on the assembly-link contradiction;
* `controlMapping` — where the remaining required control classes (missing, ambiguous,
  wrong-version, record-reference) are already exercised by carried mixed-carrier twins of
  the sealed negatives, by id;
* `guards` — seven derivation-guard self-tests the runner executes on every run in both modes
  (absent ledger mapping, contradictory ledger, self-identity relink, ambiguous pointer
  occurrence, real-taxon fabrication refusal, reconversion refusal, invalid tamper input).

## Fail-closed guarantees

The runner refuses (exit 2) on: a missing/duplicated case id, an empty suite, a carried set
that is not exactly the 92 sealed ids, moved sealed source bytes, stale recorded digests
(any twin, control, variant, chain step or ledger identity that no longer re-derives), an
unknown candidate digest, a missing candidate schema or gff3 tool in full mode, stale
provenance pins, a guard that stops refusing, and any recorded expectation whose layer cannot
be observed. Exit 1 is a verdict/expectation mismatch; exit 0 requires every recorded
expectation on the owned layers to match, with the blocked layers explicitly counted as
NOT_RUN.

## Running

```sh
# standard library only: structure, sources, derivations, digests, ledger, guards
python3 run_candidate.py --offline

# full independent observation (venv with fair-bioheaders + jsonschema + gff3-validate;
# CI pins fair-bioheaders[jsonld]==0.11.0, jsonschema==4.26.0, gff3-validator==0.1.0):
python3 run_candidate.py \
  --candidate-schema /tmp/fhgff3-candidate-2.0.json \
  --gff3-validate "$VENV/bin/gff3-validate" --verbose --report-json /tmp/candidate-report.json

# rebuild / verify the committed records after any module or sealed-suite change
python3 make_candidate_manifest.py --check
python3 make_candidate_manifest.py          # re-record (digests are mechanical; expectations
                                            # are clause text and change only by review)
```

## Integration with #49

When the reviewed #49 candidate lands (candidate base registration behind an explicit opt-in,
the 0.2 transport-overlay branch pairing the v1.0.0 citation set with schemaVersion 2.0, and
the same receipt grammar), this lane's `expectedWhenIntegrated` outcomes become executable
assertions against that exact revision: the transport/model layers move from NOT_RUN to
observed, and every difference is dispositioned on the owning issues before the target is
enabled. The pinned candidate digest is re-checked at integration; a moved #331 head requires
a re-pin and a rebuild, never a silent re-seal. This runner never invokes the checker under
test, and no expectation in this lane is derived from its output.
