#!/usr/bin/env bash
# The tests of greet.sh: each case compares the output of the script with the expected lines.
failed=0
expect() {
  local expected=$1
  shift
  local actual
  actual=$(bash greet.sh "$@")
  if [ "$actual" = "$expected" ]; then
    echo "ok: greet.sh $*"
  else
    echo "FAILED: greet.sh $*: expected '$expected', got '$actual'"
    failed=1
  fi
}
expect "Hello, Ada!" Ada
expect $'Hello, Ada!\nHello, Linus!' Ada Linus
expect ""
exit $failed
