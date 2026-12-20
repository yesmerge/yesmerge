#!/bin/bash
# One take of the README's terminal recording, on the sample project of YesMerge. The script types
# each command and then runs it for real. Before the take, the human types the yes into an
# interactive `claude` session in ~/tasklist, and tells the session to run no command.
# Run: asciinema rec --headless --window-size 100x28 -c "./take.sh <pr> '<the yes>'" take.cast
pr=$1 yes=$2
cd ~/tasklist || exit 1
prompt() { printf '\033[1;32m~/tasklist\033[0m $ '; }
# The program `clear` needs TERM, which a headless recording can lack.
clear_screen() { printf '\033[H\033[2J'; }
type_text() {
  local text=$1 i
  for ((i = 0; i < ${#text}; i++)); do printf '%s' "${text:i:1}"; sleep 0.02; done
  sleep 0.3; printf '\n'
}
type_and_run() { prompt; sleep 0.3; type_text "$1"; eval "$1"; }
clear_screen
prompt; type_text "# A real run on the sample project. The waits are cut."
type_and_run "yesmerge gate check $pr"; sleep 3
type_and_run "yesmerge approve $pr --quote \"$yes\""; sleep 2
clear_screen
type_and_run "yesmerge gate check $pr"; sleep 2.5
type_and_run "yesmerge deliver $pr"; sleep 3
