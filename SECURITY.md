# Security

## Report a security hole

Report a security hole in private, by one of these two ways:

- the form "Report a vulnerability" of GitHub, at
  <https://github.com/yesmerge/yesmerge/security/advisories/new>
- a mail to security@yesmerge.dev

Open no public issue for a security hole. Say in the report what an attacker can do, and the
steps that show it. The maintainer works on YesMerge alone and aims to answer within 14 days. The
maintainer names you in the fix's release notes, unless you ask to stay unnamed.

The newest release on PyPI gets security fixes. An older release gets none.

## What counts as a security hole

A security hole lets a person without write access to your repository make YesMerge do something,
such as:

- run a command on your machine, such as through the text of an issue, a comment or a PR
- read a secret, such as a token of the worker environment file
- write to the YesMerge database, such as through a web page that calls the dashboard

## The guard is no security boundary

The guard is the hook `yesmerge hook guard`, which judges each command of an agent before the
command runs. The guard catches a command that an agent writes by mistake, such as a merge outside
the merge gate. A command spelled to pass the guard passes it. The guard reads the text of a
command, and it cannot see what a script or a program does after it starts.

Do not trust the guard to stop a hostile agent or a hostile input. Run an agent that reads text of
strangers in a sandbox, such as a container or a virtual machine. A command that the text of a
stranger makes an agent run is a security hole, also when the guard should have caught it: report
it in private. Every other command that the guard should have caught is a bug: report it as an
issue.

## Where your code goes

The agents that build and review send your code to their vendors: Anthropic, and OpenAI or Google
when you use their agents. YesMerge itself sends no telemetry.
