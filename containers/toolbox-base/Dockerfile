# Dylen Rift — Local Toolbox Base Image (built locally on the user's machine)
# Pulls upstream MIT / NPSL packages directly so commercial distribution never redistributes restricted binaries.
# Supports both linux/amd64 and linux/arm64 natively via multi-stage builds.

# ---------------------------------------------------------------------------
# Stage 1: Compile Linux rift-runner sidecar natively for container arch
# ---------------------------------------------------------------------------
FROM rust:1.100-bookworm AS runner-builder

WORKDIR /build

COPY crates/core-domain ./crates/core-domain
COPY crates/core-security ./crates/core-security
COPY crates/rift-runner ./crates/rift-runner

# A real file, not a heredoc: the app builds through the classic builder API, which ignores heredocs.
COPY containers/toolbox-base/runner-workspace.toml ./Cargo.toml
# Same dependency versions as the desktop app, so new crate releases cannot break this build.
COPY Cargo.lock ./Cargo.lock

RUN cargo build --release --package rift-runner

# ---------------------------------------------------------------------------
# Stage 2: Build MIT Go recon/scanning tools natively for container arch
# ---------------------------------------------------------------------------
# Versions are pinned: @latest breaks whenever a release needs a newer Go than this image has.
# When raising one, check the `go` line in its go.mod against the Go version here.
FROM golang:1.27-bookworm AS tools-builder

ENV CGO_ENABLED=0
RUN go install -v github.com/projectdiscovery/subfinder/v2/cmd/subfinder@v2.17.0 && \
    go install -v github.com/projectdiscovery/httpx/cmd/httpx@v1.13.1 && \
    go install -v github.com/projectdiscovery/dnsx/cmd/dnsx@v1.3.1 && \
    go install -v github.com/ffuf/ffuf/v2@v2.3.0 && \
    go install -v github.com/projectdiscovery/nuclei/v3/cmd/nuclei@v3.11.1

# ---------------------------------------------------------------------------
# Stage 3: Minimal isolated Debian security runtime
# ---------------------------------------------------------------------------
FROM debian:bookworm-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
      bash \
      ca-certificates \
      curl \
      dnsutils \
      iproute2 \
      iptables \
      jq \
      libssl3 \
      nftables \
      nmap \
      procps \
      python3 \
      python3-pip \
    && rm -rf /var/lib/apt/lists/*

COPY --from=runner-builder /build/target/release/rift-runner /usr/local/bin/rift-runner
COPY --from=tools-builder /go/bin/subfinder /usr/local/bin/subfinder
COPY --from=tools-builder /go/bin/httpx /usr/local/bin/httpx
COPY --from=tools-builder /go/bin/dnsx /usr/local/bin/dnsx
COPY --from=tools-builder /go/bin/ffuf /usr/local/bin/ffuf
COPY --from=tools-builder /go/bin/nuclei /usr/local/bin/nuclei

# What the tools compare with. Both projects are MIT licensed. The container can't download them later:
# its firewall only lets traffic to the engagement's scope through.
ARG NUCLEI_TEMPLATES=10.5.4
ARG SECLISTS=2026.2
RUN mkdir -p /usr/share/rift/nuclei-templates /usr/share/rift/wordlists && \
    curl -fsSL "https://github.com/projectdiscovery/nuclei-templates/archive/refs/tags/v${NUCLEI_TEMPLATES}.tar.gz" \
      -o /tmp/templates.tar.gz && \
    tar -xzf /tmp/templates.tar.gz --strip-components=1 -C /usr/share/rift/nuclei-templates && \
    rm /tmp/templates.tar.gz && \
    for list in quickhits.txt common.txt raft-small-words.txt api/api-endpoints.txt; do \
      curl -fsSL "https://raw.githubusercontent.com/danielmiessler/SecLists/${SECLISTS}/Discovery/Web-Content/${list}" \
        -o "/usr/share/rift/wordlists/$(basename "${list}")" || exit 1; \
    done && \
    chmod -R a+rX /usr/share/rift
ENV NUCLEI_TEMPLATES_DIR=/usr/share/rift/nuclei-templates \
    DISABLE_NUCLEI_TEMPLATES_PUBLIC_DOWNLOAD=true

RUN mkdir -p /workspaces /run/rift && chmod 0711 /workspaces

ENTRYPOINT ["/usr/local/bin/rift-runner", "init"]
