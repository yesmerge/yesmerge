# Coding Standards

## Code in every language

- **Intention-revealing names**: Give each function, variable, class and module a name that says
  what it holds or does.
- **Full names**: Write names in full words, such as `count`, not abbreviations, such as `cnt`.
- **SRP**: Make each function, class and module do exactly one thing, with one reason to change.
- **Few parameters**: Give each function at most 3 parameters. Give a function more parameters only
  when a comment on the line that declares the function names the rejected alternative with fewer
  parameters, such as one object that holds them.
- **DRY, redundant work**: Use the existing function or component that already produces an answer,
  such as the number of open issues, instead of new code that produces the answer again.
- **DRY, duplicated logic**: Extract logic that stands in more than one place into one reusable
  function or component.
- **No magic values**: Replace a hardcoded number or string, such as a timeout of `30` seconds, with
  a named constant or a configuration setting.
- **Fail loud**: Raise an exception on an unexpected value or behavior, instead of a silent skip
  such as `except: pass`.
- **None for a normal outcome**: Return `None` or an empty value only when the missing result is a
  normal outcome of the function's logic, such as a lookup that finds no row. Otherwise, raise an
  exception.
- **One writer at a time**: When more than one code path can write the same record, file or state at
  the same time, serialize the writes, so that they run one after another. Serialize them with a
  mechanism that the database or the operating system enforces, such as a lock, a serializable
  transaction with retry, an atomic database statement or a database constraint.
- **Enforced invariants**: An invariant is a condition that the data always meets, such as one row
  per key. Enforce an invariant in the database or the operating system when one of the two can
  enforce it, such as with a unique constraint. Otherwise, check the invariant in the code.

### Scope of a change

- **Smallest change**: Make the smallest change that meets the requirement.
- **Existing code**: Keep existing code as it is unless the requirement needs the code changed.
  The rule **Cleanup in the PR** gives the one exception.
- **Cleanup in the PR**: A cleanup is a change that keeps the behavior and that no requirement asks
  for, such as a clearer name for a variable of a function that the PR rewrites. Make a cleanup in
  the PR when the cleanup changes only lines that the PR already changes for a requirement.

### Log levels

Log each line at the level whose meaning fits the line:

- CRITICAL marks a serious error that needs an immediate fix, such as an outage.
- ERROR marks a bug, or a failure that no retry and no later run repairs. ERROR also marks a failure
  when the code cannot tell whether a retry or a later run repairs the failure.
- WARNING marks a failure that a retry or a later run repairs, such as a network timeout. WARNING
  also marks a state to watch, such as a response that takes longer than usual. A WARNING line needs
  no action.
- INFO marks a step of normal operation, such as the start of a job.
- DEBUG marks a detail of normal operation, such as the path of a file that a step reads.

When one cause leads to several log lines, log only one of the lines at ERROR or CRITICAL. Log each
other line of that cause at a lower level, or remove the line.

Write into a log line what a later investigation needs. When the content is stored in a lasting
place, such as a database row or a file, write its id, or its path and line. When no lasting place
keeps the content, write the part that shows the cause, in a field of its own. Never write the
value of a secret. In a log that leaves the machine, write no personal data.

## Python code

### Type safety

- **Type hints**: Write a type hint on every function and every class attribute.
- **No `Any`**: Write a type that names the shape of the value, such as a Pydantic model, in place
  of the type `Any`. Write `dict[str, Any]` only for raw data before its validation, such as the
  result of `tomllib.loads`.

### Pydantic models

- **Outside data**: Use Pydantic models for the data that a function reads from outside the process
  or writes outside it. Such data is a CLI argument, the content of a file, a network response or a
  database row.

### Testing

- **Unit tests**: Write a `pytest` unit test for each function that holds a branch or a
  computation.
- **Parametrized cases**: Write test cases that differ only in their values as one test under
  `@pytest.mark.parametrize`.
- **System tests**: Write one system test for each end-to-end flow that the change adds or changes,
  such as a command that imports a file into the database. Start the test at the process's outer
  entry point, such as a CLI command or an HTTP route.
- **Pass-through functions**: For a function that only hands its input to another function, cover
  the function with the system test of its flow, in place of a unit test.
- **Mocks**: In a system test, mock a component, such as the GitHub client, when the component has
  its own tests that run against its real dependency, such as GitHub.

## Terms

- DRY: don't repeat yourself.
- SRP: the single responsibility principle.
