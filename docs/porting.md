# Porting existing code

This is the procedure for moving existing code into a factory project. It is
written so that an agent can follow it from start to finish without asking
anyone. If a step needs a judgement the rules below do not settle, that is a gap
in these rules: take the option that keeps behaviour identical, record it under
"Open points" in `equivalence/<piece>/README.md`, and continue.

## The one rule

A port changes where code lives and nothing about what it does. Same inputs,
same answers, same errors, same calls to other systems in the same order, same
data on record at each call. Improvements, including obvious bug fixes, are not
part of a port. Write each one down under "Found in the original" in
`equivalence/<piece>/README.md`; it can become an ordinary proposal after the port.

Whether the rule holds is decided by a program, not by reading: the equivalence
check in `equivalence/`. A port is finished when that check reports no
behaviour difference.

## Where each piece goes

Sort every function, class and constant of the original with this table. Take
the first row that fits.

| The original code | Goes to |
|---|---|
| Calls another system: HTTP, a cloud client, a queue, e-mail | an operation of an `outside` object, one object per system |
| Starts another program | an operation of the `outside` object `Shell` (one operation per program started) |
| Reads or writes files or folders that are not the service's own records | an operation of the `outside` object `Files` |
| Listens for connections or runs a server loop | an operation of an `outside` object named after what it serves |
| Reads or writes the service's own stored records | an operation of a `data` object, one object per kind of record |
| Decides something from its arguments only | an operation of a `rules` object |
| Calls several of the above in a fixed order | an operation of a `flow` object |
| A value read from the environment or a constant an operator may change | a setting (`add_setting`) on the object that reads it, with the original default |
| A constant nobody changes | `internal.py` of the object that uses it |
| A helper used by several operations of one object | `internal.py` of that object |
| An exception class of the original | no class of its own outside the object: see Errors below |
| A class that only carries values between functions | a `json` value, or the `data` object when it is what gets stored |
| The command-line entry: reading arguments, calling the work, printing, choosing the exit code | a `flow` operation `run` that takes the argument list and returns a `json` value with `exit_code`, `stdout` and `stderr`; the two lines that call it and print are not ported |
| Parsing of command-line arguments | inside that `flow` operation, with the original's own parser code |
| Text the original prints | collected and returned by the operation that the printing code went to; nothing in the project prints |
| Web framework glue, logging setup, process start | not ported; list it under "Not ported" |
| Code nothing calls, and files the service does not import | not ported; list it under "Not ported" |

A function that mixes rows is split along them: the deciding part becomes a
`rules` operation, the call becomes an `outside` operation, and the order
between them stays in the `flow` operation that replaces the function.

Names: keep the original function name as the operation name when it is valid
(`snake_case`, not `record` or `internal`). A piece split off a function is
named after what it returns or does (`scaling_limited`, `touch`). Keep every
state name, reason, outcome and error text exactly.

Objects in a project that holds several ported pieces: an `outside` object is
named after the system (`Telegram`, `Windmill`) and is shared. If it exists
already, add the operations and settings you need to it; do not create a second
one. Every other object is named `<Piece><Thing>` (`OverloadBreakerIncident`),
so two pieces never compete for a name.

Types: use the narrowest type that holds every value the original produces.
A fixed set of texts is `one_of(...)`, a list of scalars is `list(T)`, a
structured value is `json`, a point in time is `datetime`. A field the original
may leave out is `optional(...)`. Do not store a value the original does not
store, except where the table at the end of this document says so.

Settings: a setting must turn the environment text into the same value, and
fail with the same error, as the original expression does. The generated reader
strips the items of a list and has its own error text. So unless the original
reads the variable as plain text, declare the setting as `string` and parse it
in `internal.py` with the original's own expression. A variable two objects
read becomes a setting on each of them.

Stored records: one `data` object per kind of record. Where the original relies
on "create only if absent", add a unique set and insert, catching
`sqlite3.IntegrityError`; what happens then is what the original does when its
own create is refused (end the request, return the existing record, ...).
Where it relies on "write only if unchanged", use `store.update_if`. Every
write the original makes conditionally stays a conditional write of the same
record in the port, even when the value written looks unimportant: the refusal
is behaviour. A `flow` operation commits after each step the original made
durable, and always before it calls an outside object.

Errors:

- Raising stays raising and returning stays returning.
- An error the original raises on purpose keeps its text. An exception class
  without a text gets its class name in `snake_case` as the text
  (`RetryLater()` becomes `"retry_later"`).
- Across objects only two classes travel: `ValueError(text)` from a `rules` or
  `data` operation, `RuntimeError(text)` from an `outside` operation.
- An error the original does not catch must stay uncaught. So a caller never
  writes a bare `except ValueError` or `except RuntimeError` around another
  object: those also catch `UnicodeDecodeError`, `NotImplementedError` and
  errors of libraries. It catches the class and re-raises unless
  `type(error) is ValueError` (or `RuntimeError`), and an operation raises
  those two classes only where the original raises its own exception.
- Inside one object, where the original tells several of its exception classes
  apart, keep them as private classes in that object's `internal.py`.

## The equivalence check

`equivalence/<piece>/` holds a program that runs the original of one ported
piece and its port on the same inputs and compares them. `<piece>` is the name
of the original's folder. Proposals may change files there freely; the
project's own tests do not collect them. A piece touches only its own folder.

| File | Content |
|---|---|
| `equivalence/<piece>/run.py` | Runs everything. Exit code 0: no behaviour difference. 1: a behaviour difference, or `ORIGINAL_SOURCE` is not set. 2: the self-test missed a deliberate break. Reads the original from the folder named by the environment variable `ORIGINAL_SOURCE`. Makes no network call and writes nothing into the project. Starts itself with `PYTHONHASHSEED=0`, so that order which depends on hashing is the same on both sides and in every run. |
| `equivalence/<piece>/README.md` | How to run it, what it covers, and the lists named in this document. |

It compares on two levels:

1. Functions. Every function of the original that has a counterpart is called
   on both sides with the branch cases read from the original and a few thousand
   seeded random inputs.
2. Scenarios. Both sides are driven through the same scripted situations with
   only the lowest layer faked. For code that opens URLs itself, that layer is
   the function that opens a URL. For a client library that is not installed,
   it is a stand-in module with the same classes, placed before the original is
   imported. At every step it compares the calls made to other systems, in
   order and with their arguments, what is on record at the moment of each
   call, and the final records. Include:
   - every path through the original's state machine;
   - every failure of another system the original handles;
   - at each `except` of the original, an error it does not catch;
   - a process that dies after each durable write;
   - a second request that arrives just before each write of a stored record;
   - stored records the service would never write itself, for each branch of
     the original that tests for one and that the port's types can hold.

Each difference is sorted by these rules and by nothing else:

| The two sides differ in | Verdict |
|---|---|
| An answer, an error text, whether an error is raised, a call to another system, the order of calls, or a stored value that is read again later | behaviour difference: fix the port |
| Only the shape of the same information (tuple or named keys, exception class with the same text, key spelling, a column where the original has a nested key) | representation: allowed; list the translation in the README |
| A stored value that no code path ever reads, or that every path overwrites before reading; the write itself still happens on both sides | bookkeeping: allowed; name the value and show that nothing reads it |
| The moment a wrong setting is noticed (at start, or when first read) | representation: allowed |
| Something the port cannot be given, because its types cannot hold the input | not comparable: allowed; list the inputs |
| The class and text of an error raised inside a client library that the check replaces by a stand-in | not comparable: allowed; the step must still end at the same call |

The check must also show that it can fail: break the port in memory in at
least five different ways (a wrong answer, a wrong threshold, a wrong stored
value, a skipped commit, a repeated call) and confirm each one is reported.
It reports how much of the original it ran: lines and branches per file. Any
branch it did not reach is listed with the reason.

## Order of work

1. Read the original. Write the sorting table for it into
   `equivalence/<piece>/README.md`: each function, its row, its new home.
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
`equivalence/<piece>/README.md`: what was needed, what was done instead. Known cases:

| Needed | Do instead |
|---|---|
| A list of structured values as an input or field | a `json` value holding the list under one key |
| A record as an input | pass its `id`; add an integer counter field and check it with `update_if` when the caller must detect a write in between |
| One object reading another's setting | an operation on the owning object that returns it |
| Two outside objects sharing code | repeat the code in both |
| The current time | a function in the flow object's `internal.py` that tests replace |
| A setting whose text must be parsed exactly as the original does | a `string` setting parsed in `internal.py` |
| A test of one object that needs a record another object would never write | no such test in the project; cover the case with a scenario in `equivalence/` |
| A test that must change only because another object's operation changed | declare `change_operation` on the operation the test belongs to, with a note that says so |
| A third-party package the code needs | it must be listed in `factory.toml`, which a proposal cannot change: stop porting this piece and report it as blocked |
| A stored value that must keep `true` apart from `1` | an integer field; list the case as bookkeeping if nothing reads it, otherwise as an open point |
