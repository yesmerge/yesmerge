## Python code

Follow these rules in each Python file, beside the rules of the coding standard.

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

- **pytest**: Write each test as a `pytest` test.
- **Parametrized cases**: Write the parametrized test of the coding standard's rule
  **Parametrized cases** under `@pytest.mark.parametrize`.
