# shop

A small shop in two parts:

- `web/`: the prices of the shopping cart, in TypeScript. Node runs the TypeScript files without a
  build step. `npm test` in `web/` runs its tests.
- `api/`: the stock of the shop, in Python. `uv run pytest` in `api/` runs its tests.
