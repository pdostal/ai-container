FROM registry.opensuse.org/opensuse/tumbleweed:latest
ARG CODER_UID=1000
ARG CODER_GID=1000
# Native install scripts npm 12 is allowed to run. Pi installs packages as the
# coder user, so this list is applied to both root and coder below.
ARG NPM_ALLOW_SCRIPTS=protobufjs,core-js,@opencode/cli,msgpackr-extract,node-pty,@ast-grep/cli,tree-sitter-bash,pi-memory,@anthropic-ai/claude-code,node-llama-cpp,tree-sitter-go,tree-sitter-javascript,tree-sitter-python,tree-sitter-rust,tree-sitter-typescript
# Layer 1: the bulky desktop stack open-terminal's virtual desktop needs. Rarely
# changes, so keep it first, and skip recommends to avoid pulling a display manager.
RUN zypper -n ref && echo -en "\n\n\n" && zypper -n install --no-recommends \
    --allow-downgrade --allow-arch-change --allow-vendor-change \
    chromium ImageMagick ffmpeg \
    xorg-x11-Xvnc dbus-1-daemon xauth xdotool scrot xclip xrandr pulseaudio pulseaudio-utils \
    xfce4-session xfwm4 xfce4-panel xfdesktop xfce4-settings xfce4-terminal \
    xfce4-appfinder xfce4-pulseaudio-plugin thunar \
    dejavu-fonts google-noto-sans-fonts google-noto-sans-cjk-fonts google-noto-coloremoji-fonts
# open-terminal launches the Debian binary name; Tumbleweed ships the same binary as Xvnc.
RUN ln -s Xvnc /usr/bin/Xtigervnc
# Layer 2: base utilities.
RUN zypper -n install --allow-downgrade --allow-arch-change --allow-vendor-change \
    git-core git-lfs git-filter-repo gh glab gitea-tea forgejo-cli gitleaks \
    jq yq bat neovim less cnf cnf-bash ripgrep unzip expect bc ipcalc socat sudo zsh \
    chezmoi fzf zoxide sheldon \
    openssh-clients iputils nmap mtr btop sqlite3 knot knot-utils \
    python314-uv ShellCheck
# Layer 3: library packages (Perl and PHP modules, Perl distri dependencies).
RUN zypper -n install --allow-downgrade --allow-arch-change --allow-vendor-change \
    postgresql-server os-autoinst-distri-opensuse-deps \
    perl-App-cpanminus perl-BSD-Resource perl-CSS-Minifier-XS perl-CSS-Sass perl-CommonMark perl-CryptX \
    perl-DBD-Pg perl-DBIx-Class perl-DBIx-Class-DeploymentHandler perl-DBIx-Class-DynamicDefault \
    perl-DBIx-Class-OptimisticLocking perl-DBIx-Class-Schema-Config perl-DateTime-Format-Pg \
    perl-Devel-Cover-Report-Codecovbash perl-File-Copy-Recursive perl-JavaScript-Minifier-XS perl-MCP \
    perl-Minion perl-Minion-Backend-SQLite perl-Mojo-Pg perl-Mojo-RabbitMQ-Client perl-Mojo-SQLite \
    perl-Mojolicious perl-Mojolicious-Plugin-AssetPack perl-Mojolicious-Plugin-OAuth2 \
    perl-Net-OpenID-Consumer perl-Perl-Tidy perl-Pod-Markdown perl-Pod-POM perl-SQL-SplitStatement \
    perl-SQL-Translator perl-Selenium-Remote-Driver perl-Sort-Versions perl-TAP-Harness-JUnit \
    perl-Test-Exception perl-Test-Fatal perl-Test-MockModule perl-Test-MockObject perl-Test-Output \
    perl-Test-Warnings perl-Time-modules perl-aliased \
    php8-bz2 php8-ctype php8-curl php8-dom php8-fileinfo php8-gd php8-iconv php8-imagick \
    php8-intl php8-ldap php8-mbstring php8-mysql php8-openssl php8-pcntl php8-pdo php8-pgsql php8-phar \
    php8-posix php8-redis php8-smbclient php8-sqlite php8-tokenizer php8-xmlreader php8-xmlwriter php8-zip php8-zlib
# Layer 4: language toolchains and dev tooling, the layer most likely to grow.
# New base images ship busybox-diffutils, which conflicts with the real diffutils
# that make and friends pull in.
# rpmcrab-rpmlint-compat replaces rpmlint with a shim; nothing needs real rpmlint.
RUN rpm -q busybox-diffutils >/dev/null 2>&1 && zypper -n rm busybox-diffutils; \
    zypper -n install --allow-downgrade --allow-arch-change --allow-vendor-change \
    python3 python313 python313-gitlint python314 python314-pip python314-pipx python314-flake8 \
    python314-ruff python314-yamllint \
    perl ruby php8 php-composer2 azure-cli \
    go1.27 hugo cargo rust gcc-c++ make clang-tools golangci-lint taplo nodejs26 nodejs26-devel npm26 \
    osc spec-cleaner rpmcrab rpmcrab-bash-completion rpmcrab-zsh-completion \
    rpmcrab-rpmlint-compat rpmdevtools geectl geectl-bash-completion geectl-zsh-completion \
    podman python313-podman-compose \
    os-autoinst os-autoinst-devel openQA-client openqa-mon chromedriver tilth \
    obs-service-cargo obs-service-compose_kiwi_description obs-service-docker_label_helper \
    obs-service-download_assets obs-service-download_files obs-service-download_url \
    obs-service-extract_file obs-service-format_spec_file obs-service-go_modules \
    obs-service-kiwi_label_helper obs-service-kiwi_metainfo_helper obs-service-node_modules \
    obs-service-obs_scm obs-service-obs_scm-common obs-service-post_build_checks_containers \
    obs-service-recompress obs-service-set_version obs-service-source_validator obs-service-tar \
    obs-service-tar_scm obs-service-update_changelog obs-service-verify_file \
    kubernetes-client helm kustomize opentofu butane ignition combustion \
    bugwarden rtk openai-codex pi-coding-agent \
    pi-coding-agent-examples skillspector skillspector-mcp
RUN zypper ar --no-gpgcheck --refresh --priority 95 http://download.suse.de/ibs/QA:/Maintenance/openSUSE_Tumbleweed/QA:Maintenance.repo && echo -en "\n\n\n" && zypper -n in ca-certificates-suse osc-plugin-qam || true
#RUN zypper ar --no-gpgcheck --refresh --priority 95 https://download.opensuse.org/repositories/home:/mgrossu/openSUSE_Tumbleweed/home:mgrossu.repo && echo -en "\n\n\n" && zypper -n in swift-lang || true
RUN npm config set fund false \
    && npm config set allow-scripts="${NPM_ALLOW_SCRIPTS}" --location=global && npm install -g npm@latest \
    && npm install -g --prefix /usr/local --include=optional --allow-scripts="${NPM_ALLOW_SCRIPTS}" markdownlint-cli openrtk @opencode/cli pyright typescript @github/copilot @playwright/mcp @anthropic-ai/claude-code @tobilu/qmd \
    && test -x /usr/local/bin/opencode && claude --version && qmd --version
# AWS CLI v2 (the Tumbleweed aws-cli package is v1; SSO login happens on the host).
RUN cd "$(mktemp -d)" \
    && curl -fsSLO "https://awscli.amazonaws.com/awscli-exe-linux-$(uname -m).zip" \
    && unzip -q awscli-exe-linux-*.zip \
    && ./aws/install -i /usr/local/aws-cli -b /usr/local/bin \
    && aws --version | grep -q '^aws-cli/2\.'
# SUSE bedrock toolkit, pinned to the version the QE SLE guide verified.
RUN curl -fsSL https://raw.githubusercontent.com/SUSE/bedrock-toolkit/main/install.sh | VERSION=v1.3.0 INSTALL_DIR=/usr/local/bin sh -s -- bedrock \
    && bedrock --version
# Reuse an existing group when CODER_GID already exists in the base image.
RUN if getent group "${CODER_GID}" >/dev/null; then \
      group_name="$(getent group "${CODER_GID}" | cut -d: -f1)"; \
    else \
      groupadd -g "${CODER_GID}" coder; \
      group_name=coder; \
    fi; \
    useradd -u "${CODER_UID}" -g "${group_name}" -m -d /home/coder coder
RUN usermod -s /usr/bin/zsh coder
# Map all nested IDs via keep-id's parent ranges; build-time 100000+ is unmapped here.
RUN printf 'coder:1:%d\ncoder:%d:%d\n' $((CODER_UID - 1)) $((CODER_UID + 1)) $((65536 - CODER_UID)) | tee /etc/subuid > /etc/subgid
# 1Password CLI (op): no Tumbleweed package, so use 1Password's signed RPM repo.
RUN rpm --import https://downloads.1password.com/linux/keys/1password.asc \
    && zypper -n ar --gpgcheck --refresh "https://downloads.1password.com/linux/rpm/stable/$(uname -m)" 1password \
    && zypper -n install --allow-downgrade --allow-arch-change --allow-vendor-change 1password-cli \
    && op --version
# open-terminal (Open WebUI's remote machine API) in its own venv; the system
# Python stays clean, and the desktop/browser tabs use the packages from layer 1.
RUN uv venv --python 3.13 /opt/open-terminal \
    && VIRTUAL_ENV=/opt/open-terminal uv pip install --no-cache open-terminal \
    && ln -sf /opt/open-terminal/bin/open-terminal /usr/local/bin/open-terminal \
    && open-terminal --version
# Build-time tools go under /usr/local: /home/coder can be a bind mount at
# runtime (open-terminal), which hides everything installed into the image home.
RUN UV_TOOL_DIR=/opt/uv/tools UV_TOOL_BIN_DIR=/usr/local/bin \
        uv tool install graphifyy \
    && UV_TOOL_DIR=/opt/uv/tools UV_TOOL_BIN_DIR=/usr/local/bin \
        uv tool install git+https://github.com/NVIDIA/skillspector.git@v2.12.0
# The QA MCP servers come from crates.io: the QA repo carrying them is internal-only.
RUN cargo install --locked --root /usr/local ruprogress-mcp ruoqa-mcp \
    && rm -rf /root/.cargo/registry /root/.cargo/git
# Nested rootless podman wants a writable runtime dir; host uid maps to CODER_UID.
RUN mkdir -p "/run/user/${CODER_UID}" && chown coder:"$(id -gn coder)" "/run/user/${CODER_UID}" \
    && chmod 700 "/run/user/${CODER_UID}"
ENV XDG_RUNTIME_DIR=/run/user/${CODER_UID}
# open-terminal's privileged paths (multi-user workspaces, package installs).
RUN echo "coder ALL=(ALL) NOPASSWD:ALL" > /etc/sudoers.d/coder && chmod 440 /etc/sudoers.d/coder
RUN printf '#!/bin/sh\nexit 0\n' > /usr/local/bin/xdg-open && chmod +x /usr/local/bin/xdg-open
RUN mkdir -p /etc/ssh/ssh_config.d
COPY 99-ai-container.conf /etc/ssh/ssh_config.d/99-ai-container.conf
COPY --chmod=755 init.sh /usr/local/bin/init.sh
COPY --chmod=755 opencode/launch.sh /usr/local/bin/opencode-launch
COPY --chmod=755 pi/print.sh /usr/local/bin/pi-print
COPY --chmod=644 pi/print-mode-extensions /usr/local/share/pi/print-mode-extensions
COPY --chmod=644 pi/compact-messages.js /usr/local/share/pi/extensions/compact-messages.js
COPY --chmod=644 pi/skillspector.js /usr/local/share/pi/extensions/skillspector.js
COPY --chmod=755 scripts/patch_pi_mcp_adapter.py /usr/local/bin/pi-mcp-adapter-static-import
COPY skillspector/plugin.js /usr/local/share/skillspector/opencode/plugins/skillspector.js
COPY skillspector/skillspector.md /usr/local/share/skillspector/opencode/commands/skillspector.md
COPY opencode/rtk-v2.js /usr/local/share/opencode/rtk-v2.js
COPY opencode/caveman-v2.js /usr/local/share/opencode/caveman-v2.js
RUN chmod 644 /etc/ssh/ssh_config.d/99-ai-container.conf
# Mount target for the host-side $TMPDIR cache directory.
RUN mkdir -p /home/coder/.cache/tmp
RUN chown -R coder:$(id -gn coder) /home/coder
RUN export GOBIN=/usr/local/bin && \
    go install github.com/github/github-mcp-server/cmd/github-mcp-server@latest
RUN rm -rf /tmp/opencode /tmp/.bun-0-*.so /tmp/node-compile-cache
WORKDIR /home/coder
USER coder
ENV PATH="/home/coder/.local/bin:${PATH}"
# Everything per-start perf depends on lives under $TMPDIR: jiti (pi's extension
# loader) keeps its transpile cache there, Node its module-compile cache, and
# pi-subagents and pyright their state. A fresh container's filesystem is thrown
# away on exit, so the launcher bind-mounts ~/.cache from the host and creates
# ~/.cache/tmp there (see PI_CACHE_MOUNTS in src/ai_container/defaults.py):
# otherwise pi re-transpiles every extension on every start (~57s instead of ~4s).
# NODE_COMPILE_CACHE is what makes the compile-cache half of that work -- without
# it Node caches nothing there, and pi's ~3.8s of extension imports is V8
# compiling ~10MB of bundles. Worth ~0.5s per start, for every Node tool in here.
ENV TMPDIR=/home/coder/.cache/tmp
ENV NODE_COMPILE_CACHE=/home/coder/.cache/tmp/node-compile-cache
# pi's powerline footer falls back to ASCII icons ("dir" instead of a folder
# glyph) unless this is set: it infers Nerd Font support from TERM_PROGRAM/TERM,
# and here TERM=xterm-256color with no TERM_PROGRAM never matches. It cannot come
# from a shell rc file either -- pi is started by podman-init, not by a shell.
ENV POWERLINE_NERD_FONTS=1
ENV SHELL=/usr/bin/zsh
# Without a UTF-8 locale zsh miscounts multibyte prompt glyphs as multiple cells.
ENV LANG=en_US.UTF-8
# The image is the source of truth for the system-wide Claude Code install.
ENV DISABLE_AUTOUPDATER=1
# glycin's bwrap sandbox cannot mount devpts in this container; pixbuf loads fail without it.
ENV GLYCIN_DISABLE_SANDBOX=i-know-the-risks
EXPOSE 8000
