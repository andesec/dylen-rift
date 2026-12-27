# Subfinder

Asks public websites which subdomains of a domain they have seen, mostly from old certificates and crawls. Nothing is sent to the target, so it is the quietest first look at a company's outer edge.

## When it helps

The scope contains a wildcard such as `*.example.com`, and you want to know what might be under it. Forgotten names are the interesting ones: `staging`, `old`, `vpn`, `jenkins`, or a product nobody mentioned.

It doesn't help for one fixed host, an IP address, an internal name or a practice lab. Public websites have never heard of those.

## Reading the result

A name in the list was seen by someone at some time. It may be long gone. Until dnsx resolves it and httpx or Nmap gets an answer, it is a lead and not a host.

- Many names with one pattern, such as `cust-1041`, are usually one application for many customers. Look at two or three, not at all of them.
- A name that points to a hosting service with nothing behind it can be a takeover. Check its CNAME with dnsx, and say it is a suspicion.
- Names outside the scope can turn up. Leave them alone and mention them if they matter.

**Nothing found** means these websites know nothing. New, internal and wildcard-certificate names never show up here, so it isn't proof that there are none.

## What to do next

Resolve the names with dnsx, then see what answers with httpx. If the list is long, start with the names that sound like testing, administration or an older version.
