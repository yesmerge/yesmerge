#!/usr/bin/env bash
# Print one greeting for each name of the command line.
for name in "$@"; do
  echo "Hello, $name!"
done
