# HTTP: seeing and changing requests

A web page isn't one thing. When you open a shop, your browser sends dozens of small messages, and the shop answers each one. A message you send is a **request**, and what comes back is its **answer**. Tools such as ffuf do the same, only faster. **HTTP** lists every one of them, so you can look at exactly what was asked and what the target said.

Open it with the HTTP button in the title bar. It sits beside the **Shared Terminal** and can take the whole width.

## Reading a request

```
GET /api/orders/103 HTTP/1.1
Host: shop.example
Cookie: session=…
```

- **GET** is what should happen. GET reads, POST usually sends or creates something, DELETE removes.
- **/api/orders/103** is the path: which thing you want.
- **Host** is the website. Several can live on one computer.
- The lines below are **headers**, notes that go along. A cookie or token says who you are.

The answer starts with a code. **200** means "here it is", **301** and **302** "look over there", **401** and **403** "you may not", **404** "there is no such thing", and **500** that something broke on their side.

## Trying it on the practice lab

1. Launch the **OWASP Juice Shop** lab from **Practice labs**.
2. In **Tools**, run **httpx** on it. A request appears in **HTTP**.
3. Open it. The request is on one side, the answer on the other.
4. Change the first line to `GET /rest/products/search?q=apple HTTP/1.1` and press **Send**. Your copy is marked **Changed**; the original stays.
5. Now change `apple` to `juice`, send it, and press **Compare**. The lines that differ are marked.

That is most of web testing: change one thing, send it, and see what the target does differently.

## What to look for

- **Someone else's data.** Signed in as User A, you ask for an order that belongs to User B. If the shop shows it, that is a serious hole.
- **An answer that says too much**, such as a password field, an internal address or a long error.
- **A different answer to the same question.** If a signed-in and a signed-out request get the same thing, signing in may not matter.

## Changing and sending

Rift sends what you wrote. It only sets the length of the body, and fills in the login you choose under **As**. The login's value never appears in the editor, only its name.

Some requests aren't sent, and Rift says which part is the problem. Servers forgive different mistakes, so a request that can be read in two ways could reach something you excluded.

A redirect isn't followed by itself. **Follow** prepares the next request, and you decide whether to send it.

## Working on it with the agent

**Ask in Chat**, above a request, attaches it to your message together with its answer. Write what you want to know, such as "does this work for other orders too?". The agent can also find and read requests by itself, change one thing about one and send it. It asks you first when that tests or changes something, or uses a login.

It doesn't see everything you see. Passwords, tokens and cookies are replaced by stand-ins such as `[TOKEN_1]`, and personal data by ones such as `[EMAIL_1]` or `[CARD_1]`. The same value always gets the same stand-in, so the agent can still tell that two orders belong to different people. Turn hiding personal data off or on with **Hide personal data from AI** in **Scope & rules**.

This isn't complete. A name in the middle of a sentence, or in a table without field names, gets through. For real customer or patient data, turn on **Local AI only**.

## Finding something in the list

Type a word to search in addresses, or be more precise:

| Type | To see |
| :--- | :--- |
| `status:200` or `status:4xx` | answers with this code, or this kind of code |
| `method:post` | requests that send something |
| `host:api` or `path:/admin` | one host, or one part of a site |
| `from:agent` | what the agent sent; also `from:you`, `from:shell`, `from:editor` and `from:rift` |

You can also pick one run, or click **Show requests** on it in the **Queue**.

`from:rift` are Rift's own questions, sent to find out why a target doesn't answer.

## What the notes mean

- **Blocked by scope:** it never left your computer. The note says which rule stopped it.
- **Outside testing hours:** it was stopped because your testing hours were over.
- **Not sent:** Rift couldn't read it for certain, so it couldn't check where it would lead. This also happens to a few checks of Nuclei that send something other than web requests over an encrypted connection. The result of the run says how many.
- **No answer:** it was sent, and nothing came back. The note says how that failed.
- **Same as #1204:** the answer was identical to an earlier one, so it is stored once.
- **Like #1204, answer not kept:** one of many error pages of a scan that look alike. The first 20 are kept.

## Where it is kept

Requests contain passwords, tokens and other people's data. Rift encrypts them on your computer with a key from your computer's key store, and deletes them with the engagement. If the key store refuses, nothing is saved, and the list is there only until you close Rift.

**Clear traffic** removes everything, or one run. The space it takes is shown beside it.

## Everything goes through the Gateway

Whatever runs in an engagement, a tool, a command or your own shell, reaches the target only through Rift's **Gateway**. It checks each request against your scope, also when a program tries to go around it. Things to know:

- It opens encrypted connections with a certificate of its own. A program that insists on a certificate list of its own may refuse it.
- If the target's own certificate is bad or its encryption is outdated, the request goes out all the same, and Rift says so above it.
- Web requests are only passed on as HTTP/1.0 and HTTP/1.1. `curl --http2-prior-knowledge` is stopped.
- Ping and other traffic that isn't TCP doesn't get out, except for looking up names.
- What is inside SSH and other connections that aren't web traffic can't be read. **HTTP** shows only that there was one.
- In a shell or a command, every port looks open, because the Gateway accepts the connection first. Use the **Nmap** tool for ports.
