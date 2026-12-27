# AI connections

An AI connection is a server Rift can use models from. Add one in **Settings** → **AI connections** → **Add connection**.

| Type | What you need |
| :--- | :--- |
| **Orbit** | A key from Orbit on the same Mac. The address is filled in. |
| **OpenRouter** | Your OpenRouter key. The address is filled in. |
| **Other cloud provider** | The provider's address and your key. |
| **Own server** | The address of your server, such as Ollama. Add a key only if your server asks for one. |

Click **Load models**, then tick the models you want to use. Nothing is saved if the server doesn't answer or refuses the key. The first model you tick is the one new chats start with; change it under **New chats start with**.

If a server doesn't say how much a model can read or what it costs, Rift shows it as unknown.

Some servers, such as OpenAI's, don't say what can be chosen about thinking. Set it yourself under the model with **Thinking**, and pick only what the model really has: a setting it doesn't know can make it refuse.

## Say where your own server's models run

**Rift counts an own server as cloud until you say otherwise, even Ollama on this computer.** If its models really run on your own hardware, set **Models run** to **On my own device**.

Rift can't tell from the address. A server on your computer can still pass your messages to a cloud provider: LiteLLM can do this, and so can Ollama with its cloud models. When Ollama marks a model as a cloud model, Rift keeps it as cloud whatever you choose.

This matters for **Local AI only**, which allows only models on your own device.

## When a provider asks you to wait

Providers limit how much you can send in a short time. If the wait is 60 seconds or less, Rift waits and tries again by itself, up to three tries in all. **If the provider asks for longer, Rift stops and tells you how long**, so you can come back later or choose another model.

Rift only tries again while nothing has arrived. Once part of an answer is there, asking again could cost you twice, so Rift keeps that part and leaves the choice to you.

## If a server has moved

Some servers answer by pointing to another address. **Rift doesn't follow that, so your key and messages only go to the address you entered.** You'll see that the server has moved. Get the new address from the provider, then edit the connection.

## Your keys

Keys are encrypted on your computer, and Rift doesn't show them again after you save them. To replace a key, edit the connection and paste a new one. Removing a connection removes its key too.
