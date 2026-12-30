# The agent and the Queue

In **Chat** you can ask for testing, not only for answers: "Find out what is running here", or "Look for pages nothing links to". The agent runs tools inside your scope, reads the results, and goes on until it has done what you asked. Then it stops and reports.

You need a model that can use tools. The model menu says **Chat only** for one that can't. Small models on your own computer often use tools badly: they give up early, repeat themselves, or describe a run instead of starting it. If that happens, choose a larger one.

## What it does by itself, and when it asks

| The agent wants to | What happens |
| :--- | :--- |
| Read what Rift has saved, or keep the plan up to date | It just does it. You see a line in the chat. |
| Run a discovery tool, such as httpx or Nmap | It runs, unless **Discovery tools** is set to **Ask first**. |
| Run an active scan, such as ffuf or Nuclei | It asks, unless you allowed that tool before. |
| Use one of your saved logins | It asks, unless you allowed that tool before. For requests you allow each login by itself. |
| Send a request that only looks around, such as opening `/robots.txt` | It just does it, unless **Discovery tools** is set to **Ask first**. |
| Send a request that tests something, such as a changed search | It asks, unless you allowed that for this engagement. |
| Send a request that changes something, such as an order | It asks, whatever your settings are. You can allow it for this engagement. |
| Send a request that deletes something | It always asks. |
| Run any other command, such as `curl` | It always asks. |
| Run something high-impact, such as Nmap's `vuln` scripts | It always asks. |
| Reach something outside your scope | It can't. The line says **Blocked by scope**. |
| Request a path you excluded | It can't, however the path is written. **HTTP** shows the attempt as **Blocked by scope**. |

The bar at the top shows the exact command and why the agent wants it. **Allow once** covers that command only. You can **Edit** it first. If you'd rather have something else, write it into the last field: that means no, and the agent reads what you wrote.

For a request, the bar shows all of it, as it would go out. You see the real values there; the agent sees stand-ins, such as `[EMAIL_1]`. A badly built site can change something even when it is only asked for a page. Exclude the paths where you know that.

## The Queue

Everything that runs goes through one **Queue** per engagement, also what you start from **Tools** or **Plan & checklist**. Click it in the title bar to see what is running, what waits and why. You can stop something, take it out, move it up, or pause the whole Queue.

Tools run one after the other. Something that waits for your approval doesn't hold up the rest. **Run alongside** starts a waiting run right away, beside the one that goes on. That doesn't make either faster: they share your speed limit, but you see the first results of both.

The speed limit counts for everything together: tools, commands, your shell tabs and single requests. What comes too early waits its turn, and nothing is lost. What you send yourself from **HTTP** goes first. The Queue shows how fast it really goes. A download with many small requests in a command takes longer because of this.

Commands you type into a shell tab don't go through the Queue. They can't leave your scope or reach a path you excluded either.

## Watching

The **Runs** tab of the Shared Terminal shows every run live. What runs alongside gets its own tab, **Runs 2**. Single requests of the agent are in **HTTP**. If a program asks something, you can type the answer there. Ctrl+C stops what is running and, if the agent started it, pauses the agent too.

## Steering, pausing and stopping

- **Write a message** while the agent works. It reads it after the current step. If a long scan is in the way, click **Stop the scan and send now**.
- **Pause agent** in the title bar: it takes no new step. What is running goes on.
- **Stop** in the chat ends the agent's work, including what it is running.
- The agent pauses by itself after 40 steps or $5 for one message. Change this in **Scope & rules**. Rift can only count the cost of models whose prices it knows; for others only the steps count.
- **Continue** goes on from where it stopped.

Closing Rift stops whatever is running. The next time you open the chat, **Continue** picks up from there. Nothing runs twice without the agent being told it may have run before. Whatever was still waiting stays in the Queue until you resume it.

## When a target stops answering

After three failed requests in a row to the same place, Rift stops sending and finds out why: does the name still have an address, does the target accept connections, does encryption work, does its start page answer?

- **The target is fine:** the run goes on. If the next three fail as well, it is put on hold, because something in front of the target may be blocking it.
- **The target is gone:** the run is put on hold, and the Queue says for example "shop.example:443 refuses connections since 14:02". Rift looks again every 30 seconds for five minutes and goes on by itself when the target is back.
- **Nothing explains it:** the run is put on hold, and you get what failed, what Rift checked and what you could try. **Ask in Chat** puts that into the message box, so you can work it out together with the agent.

**Resume** goes on anyway, and can leave this run alone from then on. If the agent started the run and the target doesn't come back, the run ends and the agent hears why. This doesn't apply to your own shell tabs.

## Testing hours

Turn on **Testing hours** in **Scope & rules** if you may only test at certain times. You enter them in your own time. Rift keeps them in UTC, so they shift by an hour when your clocks change.

Outside these hours nothing leaves the container, not even commands you type. Runs wait in the Queue. Ten minutes before the end Rift warns you, and a scan that is still running is put on hold. You can let it go on when the hours start again, or stop it. A scan that was on hold loses its open connections, so it can miss a few answers.

## What a result means

- **Nothing found:** the tool looked and found nothing. That covers what it tried, no more.
- **Couldn't check:** the target didn't answer, or the tool couldn't do its job. This says nothing about the target.
- **Incomplete:** it was stopped, your scope changed while it ran, the target stopped answering for a while, or the Gateway stopped.

Something the agent calls a finding is what the agent believes. Look at the output behind it before you report it: click the line in the chat, then **Show the whole output**.

## Logins

Under **Files & logins** you say whether a login is a **Password**, a **Token** or a **Cookie**. Tools can send tokens and cookies with their requests. They can't sign in with a password.

The login itself never appears in a command, in the saved output or in what a model reads. Rift refuses a command that has one written into it.

## Public lookup sites

Subfinder doesn't ask your target anything. It asks public websites such as crt.sh what they know about a domain. Those websites then learn which domain you are interested in, so this is off until you turn on **Public lookup sites** in **Scope & rules**.

## Alerts

If Rift isn't in front when it needs you, your computer shows an alert with the name of the engagement. It never shows a target or a result. Turn this off with **Desktop alerts** in **Settings**.
