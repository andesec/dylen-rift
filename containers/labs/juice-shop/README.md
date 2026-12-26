# OWASP Juice Shop Practice Lab

Dylen Rift runs **OWASP Juice Shop** (`bkimminich/juice-shop:latest`, multi-arch `linux/amd64` and `linux/arm64`) strictly as a **Dedicated Container** Practice Lab:

- Attached only to an isolated per-lab Docker network (`rift-lab-juice-<slug>`), never to the Shared Persistent Container network used by other engagements.
- Preview port is bound strictly to `127.0.0.1:<ephemeral_port>` (localhost only, never `0.0.0.0`).
- Inside the lab engagement's Dedicated Container, Scope Policy pins access strictly to `juice-shop:3000` and the lab container's assigned `<ip>:3000`.
- Resetting the lab recreates the Juice Shop container cleanly on the same isolated network.
- Deleting the lab engagement removes the dedicated toolbox container, the Juice Shop container, and the isolated network.
