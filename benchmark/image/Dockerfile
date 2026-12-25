# The machine of a trajectory of the benchmark, which `benchmark/run.py` builds and starts. It starts
# from the image of `scripts/linux_scenario/Dockerfile`, which the driver builds first: Ubuntu 24.04
# with systemd and the new user `yesmerge-test`. It adds git, gh, Python, `ss` for the driver's read
# of the served commit, and one pinned version of Claude Code for every arm.
FROM yesmerge-linux-scenario

# The version of Claude Code of every arm. The protocol of the benchmark names it.
ARG CLAUDE_CODE_VERSION=2.1.358

RUN apt-get update \
    && apt-get install -y --no-install-recommends git python3 iproute2 \
    && mkdir -p -m 755 /etc/apt/keyrings \
    && curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg -o /etc/apt/keyrings/githubcli-archive-keyring.gpg \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" > /etc/apt/sources.list.d/github-cli.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends gh \
    && rm -rf /var/lib/apt/lists/*

USER yesmerge-test
RUN curl -fsSL https://claude.ai/install.sh | bash -s "$CLAUDE_CODE_VERSION" \
    && git config --global user.name yesmerge-test \
    && git config --global user.email yesmerge-test@users.noreply.github.com
USER root
