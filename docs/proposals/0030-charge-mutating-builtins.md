# Proposal 0030: Charge Mutating Builtins `mutation`

- Status: Accepted
- Accepted: 2026-12-23 by David Iach (project lead)
- Authors: Claude Code (drafted and implemented at the project lead's request)
- Created: 2026-12-23
- Discussion: https://github.com/davidiach/geno-lang/issues/244
- Supersedes: None (closes Unresolved Question 1 of proposal 0019)
- Review: No independent human technical review took place. The project lead
  accepted under the sole-maintainer provision in `GOVERNANCE.md`. Review
  received: the authoring tool's own automated review-and-fix rounds, local
  validation, and GitHub CI, Release Gate and External Apps on the
  implementation branch. These are not independent approval.
- Target: the next minor release

## Acceptance Decision

On 2026-12-23 the project lead, David Iach, was asked in the Claude Code
session that implemented the change: "Do you accept proposal 0030, the breaking
change for #244, for a minor release?" The project lead answered "I accept".
This records acceptance of the change as implemented on #326. Merging it and
choosing the release remain the project lead's own steps.

The proposal opened on 2026-12-23. The usual seven-day review period in
`docs/proposals/README.md` would have ended on 2026-12-30; the acceptance is
recorded here as an exception to it.

## Summary

The checker charges `mutation` for a builtin that changes a collection the
caller can reach, as it already does for an index write. Writes into a
collection the function allocated and kept to itself stay pure. Spec 3.5
already states this rule; 0.7.0 did not enforce it.

## Motivation

```geno
func add_one(v: Vec[Int]) -> Unit
    example vec_new() -> ()
    vec_push(v, 1)
end func
```

0.7.0 infers `add_one` pure and accepts it where a pure callback is expected,
although its caller's `Vec` grows on every call. The same function written
`v[0] = 1` is charged. Proposal
[0019](0019-local-mutation-is-not-an-effect.md) recorded the gap, and three
ways masking widened it, as a known limitation with this change as the
follow-up.

## Guide-Level Design

Filling your own collection needs no effect:

```geno
func squares(n: Int) -> List[Int]
    example 3 -> [0, 1, 4]
    let v: Vec[Int] = vec_new()
    for i in range(0, n) do
        vec_push(v, i * i)
    end for
    return vec_to_list(v)
end func
```

Changing someone else's is a `mutation`, and the effect reaches callers that
declare their effects:

```text
Type Error: Function 'main' performs undeclared effects: mutation. Declared
effects: io. First use: 'mutation' from calling 'add_one' at 8:5
  fix: Declare mutation (`geno check --fix` applies it)
```

## Reference Design

- `MUTATED_COLLECTION_PARAMS` in `geno/builtin_manifest.py` names the parameter
  each mutating builtin writes: `array_set`, `array_fill`, `vec_push`,
  `vec_set`, `vec_pop`, `set_add`, `set_remove`, `mutable_map_set` and
  `mutable_map_delete`. Their function types carry `mutation`, so one used as a
  value (`let f = vec_push`) does too.
- A call, method call or pipeline stage of one drops that `mutation` when the
  written argument is a name that is local to the writing function or lambda
  and owned (0019, section 3), or a collection allocated in the argument
  itself. A path such as `b.items` or `rows[0]` ends in a collection something
  else holds, so it stays charged, as does anything the checker cannot match.
- Ownership now starts from `let n = <fresh>` as well as `var n = <fresh>`. A
  `let` cannot be reassigned, so it holds one collection. Index writes still
  need a `var`.
- Printing, rendering and comparing (`print(v)`, `to_string(v)`, `f"{v}"`,
  `v == w`) are no longer escapes: they read the collection and keep nothing.

## Backend And Target Parity

Effects are static. No backend or generated artifact changes.

## Compatibility And Migration

**Breaking.** A program that changes a reachable collection through one of
these builtins, and declares its effects without `mutation` or passes the
function where a pure one is expected, no longer checks. It gets E310 or E300,
the codes an index write gets.

```geno
// before
func main() -> Unit with io
// after
func main() -> Unit with io, mutation
```

`geno check --fix` applies that change. A callback parameter that should accept
such a function declares it: `f: (Vec[Int]) -> Unit with mutation`. A lambda
that pushes onto a captured collection cannot be passed to `map` or `filter`;
write a `for` loop.

The changes to ownership only accept more programs.

Of the repository's examples, apps, standard library, selfhost sources and
benchmark solutions, none needed a change. One frozen case did.
`self-tail-calls` in `conformance/v0.7` passed `main`'s `Vec` to a function that
pushes onto it while declaring only `io`, which contradicts spec 3.5. The case
now declares `io, mutation`; its output is unchanged, and 0.7.0 accepts the
corrected source.

Because it rejects programs 0.7.0 accepts, this needs a minor release.

## Security And Resource Limits

None. Capabilities, not effects, are the security boundary.

## Testing And Validation

- `geno/tests/test_local_mutation_soundness.py` (`BUILTIN_WRITES`) pins the
  inferred effects and the caller-visible result on all three backends,
  including the three widenings of 0019, section 6.
- `geno/tests/test_builtin_metadata.py` runs every builtin that borrows a
  collection and checks that the ones that change it are the ones listed.
- `geno/tests/test_mutation_ownership.py` covers `let` ownership and the new
  permitted positions.

## Rollout And Observability

No flag. The changelog and the compatibility policy carry the migration.

## Alternatives

- **Warn first.** Kinder to existing programs, but a warning cannot stop the
  function from being passed as a pure callback, which is the unsoundness.
- **Charge every call of a mutating builtin.** Simpler, but it makes every
  function that builds a `Vec` impure, which 0019 set out to avoid.

## Unresolved Questions

- Calls of a local closure that only writes the function's own collection stay
  charged, as in 0019 (Unresolved Question 2, #247).
