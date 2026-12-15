# Porting existing code

This is the procedure for moving existing code into a factory project. It is
written so that an agent can follow it from start to finish without asking
anyone. If a step needs a judgement the rules below do not settle, that is a gap
in these rules: take the option that keeps behaviour identical, record it under
"Open points" in `equivalence/README.md`, and continue.

## The one rule

A port changes where code lives and nothing about what it does. Same inputs,
same answers, same errors, same calls to other systems in the same order, same
data on record at each call. Improvements, including obvious bug fixes, are not
part of a port. Write each one down under "Found in the original" in
`equivalence/README.md`; it can become an ordinary proposal after the port.

Whether the rule holds is decided by a program, not by reading: the equivalence
check in `equivalence/`. A port is finished when that check reports no
behaviour difference.

## Where each piece goes

Sort every function, class and constant of the original with this table. Take
the first row that fits.

| The original code | Goes to |
|---|---|
| Calls another system: HTTP, a cloud client, a queue, e-mail, a subprocess | an operation of an `outside` object, one object per system |
| Reads or writes the service's own stored records | an operation of a `data` object, one object per kind of record |
| Decides something from its arguments only | an operation of a `rules` object |
| Calls several of the above in a fixed order | an operation of a `flow` object |
| A value read from the environment or a constant an operator may change | a setting (`add_setting`) on the object that reads it, with the original default |
| A constant nobody changes | `internal.py` of the object that uses it |
| A helper used by several operations of one object | `internal.py` of that object |
| Web framework glue, logging setup, process start | not ported; list it under "Not ported" |

A function that mixes rows is split along them: the deciding part becomes a
`rules` operation, the call becomes an `outside` operation, and the order
between them stays in the `flow` operation that replaces the function.

Names: keep the original function name as the operation name when it is valid
(`snake_case`, not `record` or `internal`). Keep every state name, reason,
outcome and error text exactly.

Types: use the narrowest type that holds every value the original produces.
A fixed set of texts is `one_of(...)`, a list of scalars is `list(T)`, a
structured value is `json`, a point in time is `datetime`. A field the original
may leave out is `optional(...)`.

Stored records: one `data` object per kind of record. Where the original relies
on "create only if absent", add a unique set and insert, catching
`sqlite3.IntegrityError`. Where it relies on "write only if unchanged", use
`store.update_if`. A `flow` operation commits after each step the original made
durable, and always before it calls an outside object.

Errors: an error the original raises on purpose keeps its text. Use
`ValueError(text)` for refusals decided by rules and `RuntimeError(text)` for
failures of another system. An error the original does not catch must stay
uncaught: do not widen an `except`.

## The equivalence check

`equivalence/` holds a program that runs the original and the port on the same
inputs and compares them. Proposals may change files there freely; the
project's own tests do not collect them.

| File | Content |
|---|---|
| `equivalence/run.py` | Runs everything and exits with 0 only when there is no behaviour difference. Reads the original from the folder named by the environment variable `ORIGINAL_SOURCE`. Makes no network call. |
| `equivalence/README.md` | How to run it, what it covers, and the lists named in this document. |

It compares on two levels:

1. Functions. Every function of the original that has a counterpart is called
   on both sides with the branch cases read from the original and a few thousand
   seeded random inputs.
2. Scenarios. Both sides are driven through the same scripted situations with
   only the lowest layer faked (for HTTP, the function that opens a URL). At
   every step it compares the calls made to other systems, in order and with
   their arguments, what is on record at the moment of each call, and the final
   records. Include every path through the original's state machine, every
   failure of another system the original handles, a process that dies after
   each durable write, and the same request arriving twice.

Each difference is sorted by these rules and by nothing else:

| The two sides differ in | Verdict |
|---|---|
| An answer, an error text, whether an error is raised, a call to another system, the order of calls, or a stored value that is read again later | behaviour difference: fix the port |
| Only the shape of the same information (tuple or named keys, exception class with the same text, key spelling, a column where the original has a nested key) | representation: allowed; list the translation in the README |
| A stored value that no code path reads before it is overwritten | bookkeeping: allowed; name the value and show that nothing reads it |
| Something the port cannot be given, because its types cannot hold the input | not comparable: allowed; list the inputs |

The check must also show that it can fail: break the port in memory in at
least five different ways (a wrong answer, a wrong threshold, a wrong stored
value, a skipped commit, a repeated call) and confirm each one is reported.
It reports how much of the original it ran: lines and branches per file. Any
branch it did not reach is listed with the reason.

## Order of work

1. Read the original. Write the sorting table for it into
   `equivalence/README.md`: each function, its row, its new home.
2. Write the equivalence check for the functions that only decide (level 1),
   with the port side still missing.
3. Port in proposals, in this order: `rules`, `outside`, `data`, `flow`. After
   each proposal run `factory validate` and the equivalence check.
4. Add the scenarios (level 2) once the `flow` object exists.
5. Repeat: run the check, fix the port, until it reports no behaviour
   difference. Never change the original, and never change the check to hide a
   difference; a new allowed translation needs its line in the README.
6. Finish with `factory validate` passing and the check exiting 0.

## When the factory cannot express something

Do not work around the factory's rules. Choose the nearest design the rules
allow that keeps behaviour identical, and add one line under "Factory gaps" in
`equivalence/README.md`: what was needed, what was done instead. Known cases:

| Needed | Do instead |
|---|---|
| A list of structured values as an input or field | a `json` value holding the list under one key |
| A record as an input | pass its `id`; add an integer counter field and check it with `update_if` when the caller must detect a write in between |
| One object reading another's setting | an operation on the owning object that returns it |
| Two outside objects sharing code | repeat the code in both |
| The current time | a function in the flow object's `internal.py` that tests replace |
