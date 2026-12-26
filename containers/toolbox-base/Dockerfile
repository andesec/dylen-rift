# Dylen Rift — Local Toolbox Base Image (built locally on the user's machine)
# Pulls upstream MIT / NPSL packages directly so commercial distribution never redistributes restricted binaries.
# Supports both linux/amd64 and linux/arm64 natively via multi-stage builds.

# ---------------------------------------------------------------------------
# Stage 1: Compile Linux rift-runner sidecar natively for container arch
# ---------------------------------------------------------------------------
FROM rust:1.85-bookworm AS runner-builder

WORKDIR /build

COPY crates/core-domain ./crates/core-domain
COPY crates/core-security ./crates/core-security
COPY crates/rift-runner ./crates/rift-runner

# Container-only workspace manifest excluding desktop Tauri/GTK dependencies.
RUN cat <<'EOF' > Cargo.toml
[workspace]
resolver = "2"
members = [
    "crates/core-domain",
    "crates/core-security",
    "crates/rift-runner",
]

[workspace.package]
version = "0.1.0"
edition = "2021"
license = "LicenseRef-Dylen-Rift-Source-Available-1.0"

[workspace.dependencies]
core-domain = { path = "crates/core-domain" }
core-security = { path = "crates/core-security" }
serde = { version = "1", features = ["derive"] }
serde_json = "1"
thiserror = "2"
uuid = { version = "1", features = ["v4", "serde"] }
chrono = { version = "0.4", features = ["serde"] }
tokio = { version = "1", features = ["rt-multi-thread", "macros", "sync", "time", "io-util", "io-std", "net", "process", "signal"] }
tracing = "0.1"
tracing-subscriber = { version = "0.3", features = ["env-filter"] }
ipnet = { version = "2", features = ["serde"] }
sha2 = "0.10"
hex = "0.4"
base64 = "0.22"
regex = "1"
aho-corasick = "1"
zeroize = { version = "1", features = ["derive"] }
chacha20poly1305 = "0.10"
argon2 = "0.5"
rand_core = { version = "0.6", features = ["getrandom"] }
portable-pty = "0.8"
alacritty_terminal = "0.26"
libc = "0.2"
EOF

RUN cargo build --release --package rift-runner

# ---------------------------------------------------------------------------
# Stage 2: Build MIT Go recon/scanning tools natively for container arch
# ---------------------------------------------------------------------------
FROM golang:1.23-bookworm AS tools-builder

ENV CGO_ENABLED=0
RUN go install -v github.com/projectdiscovery/subfinder/v2/cmd/subfinder@latest && \
    go install -v github.com/projectdiscovery/httpx/cmd/httpx@latest && \
    go install -v github.com/projectdiscovery/dnsx/cmd/dnsx@latest && \
    go install -v github.com/ffuf/ffuf/v2@latest && \
    go install -v github.com/projectdiscovery/nuclei/v3/cmd/nuclei@latest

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

RUN mkdir -p /workspaces /run/rift && chmod 0711 /workspaces

ENTRYPOINT ["/usr/local/bin/rift-runner", "init"]
