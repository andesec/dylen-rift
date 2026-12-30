# Testing an API

An API hands out data and does things for whoever asks in the right form. Most serious holes in one aren't exotic: it forgets to check who is asking, or for what. Scanners can't see that, because every answer looks fine on its own. You can, by comparing.

## Learn it first

Collect the requests before you change any. `list_requests` shows what was sent already. A description of the API, often at `/openapi.json`, `/swagger.json` or `/api-docs`, names requests the website never makes. The website's own scripts name paths too.

For each request that matters, note what it does, what identifies the thing it is about (an order number, a user ID), and who should be allowed to do it. Those notes are the test plan.

## Change one thing at a time

Start from a saved request with `from`, so everything you don't change stays right. Send it unchanged first: if that doesn't give the answer you know, nothing after it means anything. Then change one thing and compare status, size and content with the first answer.

## What to look for

- **Someone else's things.** Ask for another number with the same login. Reading order 104 as the owner of 103 is the most common serious hole. It needs two accounts to prove: one that owns the thing, one that doesn't. Stand-ins help here: a different `[EMAIL_n]` means a different person.
- **No login at all.** Leave the login out and see whether the answer changes. Requests from saved traffic go without it unless you ask to keep it.
- **More than the role allows.** Try what an administrator's page asks for, with an ordinary account.
- **More in the answer than on the page.** The website may show a name while the API sends the whole account.
- **Fields nobody offered.** If an answer shows `role` or `price`, find out whether a request can set it. That changes data, so explain it to the person first.
- **Values nobody expected.** A quote, a very long text, a negative number, a list where a number belongs. An error that names a database or a file is a lead, not a hole yet.
- **Other methods and versions.** `/v1/` may still answer after `/v2/` got its checks. OPTIONS sometimes says which methods there are.

## Reading answers

The status isn't the verdict. Some APIs answer 200 with an error inside, and some answer 403 after doing what was asked. 401 means it doesn't know who you are, 403 that it does and says no, 404 often that it doesn't want to say. Compare the content.

An empty list for someone else's number is a good sign. The same data as for the owner is a finding. Data that is public anyway is neither, so know what a stranger sees before you call it one.

## Prove it with the least

One other record, read once, proves missing access control. Don't walk through all the numbers: these are other people's data, and the count adds nothing. Don't prove a hole by changing or deleting something that isn't a test account's own, and ask the person before you change anything.

Report the request, who sent it, what came back and what should have come back.
