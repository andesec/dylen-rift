# Nmap

Finds open TCP ports on a host or address range, and asks each one what runs there. Rift tries the ports first, and Nmap then looks at the open ones.

## When it helps

Use it once per host to see everything that listens, not only the website. Databases, admin panels and test servers on odd ports are where the surprises are.

Skip it when the scope names a single port, except to learn the service behind it. Behind a CDN you would scan the CDN.

## Choosing options

- Without `ports` it tries the 100 most common ones, which takes a minute or two at a normal speed limit and finds most things.
- `ports` for a wider look, such as `1-10000`, when the host matters and the short scan showed something unusual. Work out the time first: ports divided by the speed limit, several times over. All 65,535 ports at 15 per second is more than an hour.
- `scripts: default` gathers names and settings from open ports. For certificates and encryption use Nuclei. Useful on hosts that aren't websites. It asks first.
- `scripts: vuln` attacks services to see whether they break. It asks every time, and it can crash old software. Only suggest it with a reason, and say what could happen.

## Reading the result

- Always use this tool, not `nmap` in a command: to a command, every port looks open, because its connections go through Rift's Gateway.
- **Open** means something accepted a connection. Only open ports are saved.
- The service name is a guess from the port number unless a product is given with it. Port 8080 called "http-proxy" is often just a web application.
- A host where everything seems open is usually a firewall that answers for everyone. Don't report that as a hundred services.
- A version is what the software says about itself. See whether a known hole really applies before you mention it.

**Nothing found** is about the ports that were tried. Say which ones. **Couldn't check** means the host never answered at all.

## What to do next

Give web ports to httpx. For everything else, name the service, say what it is normally for, and whether it should be reachable from here.
