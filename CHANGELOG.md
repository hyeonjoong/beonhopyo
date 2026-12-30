# Changelog

## 0.1.1 (2026-12-30)

- An amount that could not be read was silently taken as a name. `--pool api=60/minutes`, `memory=12G`, `memory=1,000MB` or `web=3000-3010` became one or two things with odd names instead of a rate, a size or ports. They are now refused with the right way to write them.
- `take` and the MCP tool `take_ticket`, called under `beonhopyo run`, waited for the ticket they already ran under and left a waiting ticket behind that held up everybody else for up to 5 minutes. They now say that the ticket covers the request, or refuse to wait, as `run` inside `run` always did.
- `BEONHOPYO_HOME` with `~` or a relative path made separate state in every folder, so nothing was shared. `~` now works and a relative path is refused.
- The example said that pool names may hold a slash, but not that such a name needs quotes in beonhopyo.toml: `[pool."shop/testdb"]`. The messages now say so.
- The message about missing MCP support named a package that is not on PyPI. It now gives the address that works.
- Clearer messages for a forgotten `--`, for a name that resembles a known pool, for two agents with the same name and for a folder that was removed.

## 0.1.0 (2026-12-30)

First release: `run`, `take`, `wait`, `give`, `keep` and `status`, pools with names, counts, sizes and rates in beonhopyo.toml or on the command line, tested ports, recovery after kill -9, and an MCP server.
