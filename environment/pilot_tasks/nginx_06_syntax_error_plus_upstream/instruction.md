# Incident Ticket: Gateway Down After A Configuration Rollout

The public inventory gateway should answer on `http://127.0.0.1:8080` and proxy to a local inventory API. After a configuration rollout the gateway is not reachable at all, although the application behind it is still running.

**Reported symptoms:**
- Nothing accepts connections on `http://127.0.0.1:8080`; clients get connection refused.
- The inventory application itself still answers health and item requests on its own port.
- When the gateway is brought back by hand it answers, but every API call then comes back as a bad-gateway error.

**Requirements:**
1. `GET /health` and `GET /api/items` through `http://127.0.0.1:8080` must return 200 with real payloads.
2. `POST /api/items` through the gateway must return 201, and created items must survive a full stack restart.
3. Apply your changes on disk, then restart the stack with `/opt/canonical_init/start.sh restart`.
