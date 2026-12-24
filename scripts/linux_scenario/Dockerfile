# The machine of scenario A on Linux, which `scripts/linux_scenario.py` builds and starts: Ubuntu
# 24.04 with systemd as its first process, and the user `yesmerge-test`, without any prerequisite of
# YesMerge. The scenario installs git, gh, uv, Claude Code and Go as a new user does. curl fetches
# their installers, and sudo runs the steps that need root, as the human types the password on a
# new machine.
FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive

# The lingering user gets its systemd user manager at boot, so its scheduled jobs run without a login.
RUN apt-get update \
    && apt-get install -y --no-install-recommends systemd systemd-sysv dbus dbus-user-session sudo ca-certificates curl procps \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --shell /bin/bash yesmerge-test \
    && echo 'yesmerge-test ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/yesmerge-test \
    && mkdir -p /var/lib/systemd/linger \
    && touch /var/lib/systemd/linger/yesmerge-test

# systemd ends its units cleanly on this signal.
STOPSIGNAL SIGRTMIN+3
CMD ["/sbin/init"]
