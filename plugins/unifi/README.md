# UniFi

UniFi: your UniFi network on the rack, read from the console's own local API. Nothing
goes to the cloud.

- **Internet now**: download and upload this moment, big, with ten minutes as a graph.
- **On your network**: how many devices, Wi-Fi against wired (and VPN).
- **Gear**: every gateway, switch and access point with its state; offline gear first,
  and a take-over when something drops off.
- **Busiest right now**: who is using the most bandwidth.
- **Last speed test**: the console's own result and when it ran.

Without RackTicker's own **Network** screen you still get latency and uptime; this adds
what only the console knows.

## Setup

1. In UniFi Network (version 9 or newer), open **Settings → Control Plane →
   Integrations** and **Create API Key**. Copy it; it is shown once.
2. Install this plugin, then in its settings type the console's address (like
   `192.168.1.1`) and paste the key. The key box hides it.

The busiest-users and speed-test screens use the Network application's older API.
Newer consoles open it to API keys too; where one does not, those two screens are
left out and the rest work.

## Install

Paste this **folder URL** into RackTicker → Plugins → Add a plugin:

```
https://github.com/costamesatechsolutions/rackticker-community-plugins/tree/main/plugins/unifi
```

## Licence

AGPL-3.0-only, the same as RackTicker. Built by [Costa Mesa Tech Solutions](https://github.com/costamesatechsolutions).
