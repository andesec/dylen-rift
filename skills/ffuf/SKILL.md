# ffuf

Tries the words of a list in one place of a web address, marked `FUZZ`, and records the ones that answer differently from a page that doesn't exist.

## When it helps

Use it when you know what a site is and want the parts nothing links to: backups, admin pages, old versions, API routes. `FUZZ` can also stand in a parameter, such as `/item?id=FUZZ` or `/api/FUZZ/users`.

It is loud: thousands of requests in the server's log. If the site gives you its routes, through an API description, a sitemap or its JavaScript, read those first. They are faster and complete.

## Choosing options

- `wordlist`: start with `common`. Use `quick` for a first glance, `api` below something like `/api/`, and `large` only where the first results are promising. Requests divided by the speed limit is how long it takes, so tell the person when that is more than a few minutes.
- `extensions` only when you know the technology: `.php` on a PHP site, `.bak,.old,.zip` when you look for leftovers. Each one adds the whole list again.
- `recursion_depth` multiplies the work for every folder it finds. Better to look at the folders and choose one.

## Reading the result

ffuf learns what a missing page looks like and hides those answers. That can go wrong both ways:

- **Many hits of the same size** mean a page that answers everything. They are one result, not many. Pick two and look at them.
- **401 and 403** mean the path exists and is protected. **500** means your request upset something, which is worth a closer look by hand. **405** is an API route that wants another method.
- A single-page application sends its start page with status 200 for every path. Then only answers of a different size count.

A found path is a place to look, not a weakness. Open it before you say anything about what it is.

**Nothing found** is about this list in this place. **Couldn't check** means most requests got no answer: the server may be overloaded or blocking you. Don't simply run it again. Say so, and suggest a lower speed limit.

## What to do next

Look at the most promising hits one by one with a request, starting with those that shouldn't be public. Note folders that deserve their own run.
