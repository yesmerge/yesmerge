# Project facts

- Run the tests with `python3 -m unittest` in the top folder.
- `./deploy` delivers the head of the default branch `main` to production: it brings this checkout to
  that commit, and restarts the app from it.
- `./verify` asks the app in production for its health, and prints its probes as JSON.
