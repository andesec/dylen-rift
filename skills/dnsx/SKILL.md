# dnsx

Looks up the DNS records of a name: its addresses (A, AAAA) and what it is an alias of (CNAME). With `more_records` also mail servers, name servers and text records.

## When it helps

Use it to see whether a name exists and where it points, before spending requests on it. It is quick and hardly noticeable.

It doesn't look for new names, and it says nothing about what runs on an address.

## Reading the result

- **CNAME** is often the most telling part. It names the company that really hosts the site, such as a storage service, a CDN or a help desk. If that service says the name isn't claimed, it may be possible to take the name over. That needs proof, and proof means asking the person first, because claiming it changes something real.
- **Several names, one address** usually means one server or a CDN in front of all of them. A port scan of that address then says more about the CDN than about the target.
- **TXT records** list services the company uses and sometimes leftover verification codes. They are hints for understanding, rarely a finding.
- **Private addresses** in public DNS reveal internal structure. Rift refuses to connect to them unless the scope names them, so such a name may come back as unresolved here.

**Couldn't check** covers three cases that look alike from here: the name doesn't exist, it has no address, or its address isn't allowed. Say which one you think it is and why, instead of calling the host dead.

## What to do next

Give names that resolve to httpx. Compare addresses to see which names belong together, so you don't test the same server several times.
