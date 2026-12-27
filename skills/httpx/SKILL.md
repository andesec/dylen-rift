# httpx

Requests a web address and records the status, title, server software and the technologies it recognizes. It is the cheapest way to learn what something is.

## When it helps

Start here for any host that may have a website, and come back to it to check a handful of paths at once with `paths`. For a target on an unusual port, name the port: `app.example:8443`.

It only makes simple requests. To read a page, look at headers closely or send a body, use a command such as `curl`.

## Reading the result

- **Status:** 200 answers. 301 and 302 lead elsewhere, often to a login; `follow_redirects` shows where. 401 and 403 mean something is there and protected, which is often more interesting than an open page. 404 on the root doesn't mean the server is empty: APIs often have nothing at `/`.
- **Title and size** tell default pages, login pages and error pages apart quickly. The same title and size on many paths means one page answers for everything.
- **Technologies** are guesses from small signs. A version number is what the server claims, and distributions fix holes without changing it. Treat "old version" as a reason to look, not as a finding.
- A security product in front, such as a CDN or firewall, changes what every later scan sees. Notice it now.

With a login, compare with the same request without one. A page that looks the same either way tells you the login didn't matter there, or didn't work.

**Couldn't check** means nothing answered. Before calling a host down, consider the wrong port, http instead of https, and a server that only answers to its real name.

## What to do next

Follow what you learned: a framework suggests its usual paths, an API suggests looking for its description (`/openapi.json`, `/swagger`), a login suggests asking which test accounts there are. Use Nmap when the site hints at more services.
