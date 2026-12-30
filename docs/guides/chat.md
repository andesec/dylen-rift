# Chat

Open **Chat** under an engagement to ask about it, for example "What have we found so far?", or to have something tested. How testing works is in [The agent and the Queue](agent-and-queue.md). You need at least one model first; see [AI connections](ai-connections.md).

The model can read what Rift has saved for this engagement: discovered hosts, endpoints and services, the plan, the scope, past terminal commands with their output, and uploaded files. Each time it does, a line in the chat says what it read. Click the line to see exactly that text.

## Writing

- Type **@** to attach something from the engagement: the plan, a command, a host or a file.
- Use the paperclip to attach a file. The engagement's container has to be running, because files are kept there. With the container running, pasted text of 20,000 characters or more is attached as a file too.
- You can write the next message while an answer is being written. It waits above the message box and is read after the current step. After an answer that failed, was stopped or paused, it waits until you click **Send now**.
- **Fork** copies a chat up to a message, so you can try another idea without losing the first one.

If a chat's model is no longer offered, choose another one in the model menu. Rift never switches by itself.

### When a model declines

Some providers don't take security work, whatever the question is, because Rift tells the model honestly that it is helping with a penetration test. Rift then shows what the provider said. It never hides what the work is about to get around that, and never switches models by itself. Choose another model and click **Try again**.

Links in an answer show where they go and open only when you click them. Pictures are never loaded, because an address can carry data to whoever owns it.

## Thinking

Next to the model name you can choose how long the model thinks before it answers. More thinking helps with hard questions, but is slower and usually costs more.

You only see the levels a model really has: some have Low to Max, some only Off and On. There is no menu when nothing can be chosen, because the model never thinks, always thinks the same way, or its server doesn't say. Rift remembers the level you last chose for each model and starts new chats with it there. Models from Ollama start with thinking off.

With some models, changing the level in a long chat makes the next message cost more, because the provider has to read the chat again.

## What a cloud model gets to see

Before anything leaves your computer, Rift replaces your saved logins, and anything that looks like a password or token, with a stand-in such as `[TOKEN_1]`. The same secret always gets the same stand-in within an engagement, so the model can still tell you that a login also works on a second host. In a JWT only the signature is hidden, because the claims are often what you are testing.

- **Saved values shorter than 6 characters aren't hidden.** Hiding a word like "admin" everywhere would ruin the text.
- Saved chats keep the stand-ins, whichever model you use.
- **Personal data from your targets** gets stand-ins too, such as `[EMAIL_1]`: names, addresses, phone numbers, and ID, card and health data. What you type yourself is sent as you wrote it. This isn't complete, so use **Local AI only** for real customer or patient data. The switch is **Hide personal data from AI** in **Scope & rules**.
- If your computer doesn't let Rift unlock your saved logins, Rift doesn't know what to hide. It sends nothing to cloud models until you click **Unlock logins**. Models on your own device still work.
- With **Local AI only** on in **Scope & rules**, cloud models can't be used in that engagement. Turning it on stops an answer that is on its way from one.

Everything else you write or attach, and everything the model looks up, does go to the provider of the model you chose. For a client who doesn't allow that, turn on **Local AI only**.

## Long chats

A model reads the whole chat again for every message. Providers charge much less for the part they have read before, so Rift never changes earlier messages. It makes an exception when you save a new login that already appears in the chat: it hides it there too, and that one message costs more.

When a chat fills three quarters of what its model can read, Rift has the model summarize the start and tells you. You can still read everything. If a server doesn't say how much its model can read, Rift asks you.

A chat also pauses after a number of steps or an amount spent on one message, so a model can't go on forever. Both limits are in **Scope & rules**. Click **Continue** to go on.

## What it costs

The model menu shows what this engagement has spent and how much came from cache. **AI activity** lists every call, including failed ones. A cost with "~" is worked out from the list price, because the provider didn't name one. A cost Rift doesn't know is shown as unknown and left out of the sum.
