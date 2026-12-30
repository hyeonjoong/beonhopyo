# beonhopyo

Numbered tickets for ports, test databases, simulators and other things that parallel agents on one machine must share.

Agents that work side by side collide on what exists only once. In a 2026 preprint that put coding agents from several vendors in one container, the Claude models lost the contested resource (a port, disk space, a CPU budget or a git checkout) in 19 of 63 agent-runs ([doi 10.20944/preprints202612.2000](https://doi.org/10.20944/preprints202612.2000.v1), abstract). The error an agent then sees, such as "address already in use", looks like a broken program.

A beonhopyo is the numbered ticket you draw at a Korean bank. This one works the same way: draw a number, wait for your turn, use the thing, give it back.

[한국어 안내](https://github.com/hyeonjoong/beonhopyo/blob/main/README.ko.md) | [Design notes (Korean)](https://github.com/hyeonjoong/beonhopyo/blob/main/docs/planning.ko.md)

## Start

```bash
pip install git+https://github.com/hyeonjoong/beonhopyo
```

Put it in front of the command:

```bash
beonhopyo run --need testdb --need port:3000-3010 -- npm test
```

It waits until the test database and one of these ports are free, runs the command with `BEONHOPYO_PORT` set, passes on its exit code and gives both back. `beonhopyo status` shows what is going on:

```
Held
  #1 npm test: testdb, port 3000-3010, for 3s
      BEONHOPYO_TESTDB=1
      BEONHOPYO_PORT=3000
  #2 reviewer: memory=8GB, for 2s, 14m left
      BEONHOPYO_MEMORY=8GB
Waiting, in this order
  #3 npm test: testdb, for 2s
      testdb is held by #1
  #4 builder: memory=6GB, for 1s
      memory=6GB does not fit: 4GB of 12GB free
Pools
  memory: 8GB of 12GB used
  testdb: 1 of 1 used
```

Tell your agents about it in one line of CLAUDE.md or AGENTS.md:

```
Other agents work on this machine. Run the tests as: beonhopyo run --need testdb -- npm test
```

With several units of one kind, `BEONHOPYO_PORT` is a list such as `3000,3001`, and `BEONHOPYO_PORT_1` and `BEONHOPYO_PORT_2` are the single ones, in the order you asked.

The variables are set for the command. To use one inside the command line itself, let a shell read it there: `beonhopyo run --need port:3000-3010 -- sh -c 'npm start -- --port $BEONHOPYO_PORT'`.

## What can be shared

A plain name such as `testdb` is something that exists once. A port needs no declaration either. Everything else goes into `beonhopyo.toml` in the project, or into the state folder for the whole machine ([full example](https://github.com/hyeonjoong/beonhopyo/blob/main/examples/beonhopyo.toml)):

| kind | in beonhopyo.toml | on the command line | request |
|---|---|---|---|
| exists once | nothing | nothing | `--need testdb` |
| ports | nothing | nothing | `--need port:3000-3010` |
| things with names | `[pool.simulator]` `names = ["iPhone 17", "iPad"]` | `--pool "simulator=iPhone 17,iPad"` | `--need simulator` |
| several of a kind | `[pool.gpu]` `count = 2` | `--pool gpu=2` | `--need gpu=2` |
| an amount | `[pool.memory]` `total = "12GB"` | `--pool memory=12GB` | `--need memory=4GB` |
| uses per time | `[pool.api]` `per_minute = 60` | `--pool api=60/min` | `--need api=5` |

A name means the same pool in every project on the machine. If two projects have separate test databases, call them `shop/testdb` and `blog/testdb`. In the file such a name needs quotes: `[pool."shop/testdb"]`.

## Work that is not one command

```bash
beonhopyo take --need simulator --as reviewer --for 20m
```

This prints the ticket number and what you got. `beonhopyo give 12` gives it back and `beonhopyo keep 12 --for 20m` asks for more time. If it is not your turn within 90 seconds, the command ends with exit code 75 and the ticket keeps its place. Go on with `beonhopyo wait 12`. That fits agents whose shell commands are cut off after a minute or two.

The same is available over MCP, for agents without a shell (`pip install "beonhopyo[mcp] @ git+https://github.com/hyeonjoong/beonhopyo"`):

```bash
claude mcp add beonhopyo -- beonhopyo serve
```

## How it works

- State is one SQLite file in your user's state folder. There is no server. Each change is one transaction.
- One request gets everything it needs at once, or nothing yet. Nobody holds the database while waiting for a port, so two requests cannot block each other. A command that already runs under a ticket, or a named agent that already holds one, gets a second ticket only if nothing has to be waited for.
- Tickets are served in order of their number. A later one may go first only if it takes nothing that an earlier one is waiting for. So a request for 10 GB is not overtaken forever by requests for 1 GB.
- A port is handed out only after it could really be bound on the IPv4 and IPv6 wildcard and loopback addresses, so programs that know nothing about beonhopyo are noticed too. A low port that only root may bind, such as 80, is tested by connecting to it instead.
- A holder is remembered by process number and start time, so a number that was reused by the system is not mistaken for the old holder. If the wrapper is killed, the ticket stays with the command until that ends too. Tickets from `take` end with their time limit, or with the process given as `--pid`.

## What was tested

- 76 tests on macOS (one more runs only on Windows), many with real processes and ports: kill -9 of the wrapper, of the command and of a waiting process, order of arrival, reused process numbers, 24 processes at once, and 4000 random operations checked against a separate model.
- A 40 second run outside the test suite: 655 wrapped commands competing for GPUs, a database and ports, with kill -9 sent to 172 of the wrappers at random moments. No unit was ever used twice at the same time and nothing was left behind.
- Five Claude Haiku agents at the same time were asked to run a 10 second check that needs a fixed port and a database file. One trial each way:

| | agents that reported PASS | runs of the check | failed runs |
|---|---|---|---|
| told only the command | 3 of 5 | 9 | 6 |
| told to run it through beonhopyo | 5 of 5 | 5 | 0 |

The other two agents gave up and reported FAIL because the port was in use. The code was fine. The second group was also told what the check needs, so this shows that agents use the tool correctly, not how large the effect is. Three more agents did the same over MCP and all passed one after another.

## Limits

- It is an agreement, not a fence. A program that does not ask is not stopped. Between the test of a port and its use, such a program can still take it.
- Memory is only counted, not measured or enforced.
- When a command ends but leaves a background process behind, the ticket is given back. For ports the test notices the leftover process, for other things nothing does. The same holds if a wrapper is killed in the few milliseconds between starting the command and writing down its number.
- Commands started inside one `run` share its ticket. If they ask for the same thing again, they get it at once and are not kept apart from each other.
- An agent that runs `take` twice without `--as` can hold one thing while it waits for another. Ask for everything at once. Time limits end such a block.
- When a time limit runs out, the ticket goes to the next in line even if the old holder is still working. Time limits follow the system clock, so they also run while the computer sleeps, and a `take` that was still waiting can lose its place when it sleeps for more than 5 minutes. Tickets of `run` have no time limit.
- One machine and one user. Containers and other users have their own state unless you share the folder with `BEONHOPYO_HOME`, and a network folder will not do.
- On Windows, npm and other batch files are run by cmd.exe, which replaces `%NAME%` in an argument by the variable of that name.
- On macOS a port that a program uses only on one outside address, not on all or on localhost, is not noticed.

Related: [Arbiter](https://github.com/RESMP-DEV/arbiter) (Rust, macOS and Linux) is the closest tool the search found. It also guards worktrees and git, which beonhopyo does not. [SimLease](https://github.com/jdelaire/SimLease) does much more for iOS simulators, and [AGCoord](https://pypi.org/project/agcoord/) can enforce CPU and memory on Linux.

## Development

```bash
pip install -e ".[test]"
```

```bash
pytest -n 3
```

The core has no dependencies. MIT license.
