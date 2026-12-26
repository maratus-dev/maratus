# Security

## Reporting

Please do not open a public issue for a hole. Use **Report a vulnerability** on the repository's *Security* tab (GitHub's private reporting): a model, a request and what it reached are enough.
You will get an answer there; a fix is published with a note of who found it, unless you prefer not to be named.

Only the latest version is repaired while the library is young.

## What is trusted and what is not

- **A request is not trusted.** It may come from an assistant, a web page or a BI tool. It can name only what the model defines; its values become escaped literals; its formulas are rebuilt from a short list
  of allowed functions. A request that runs SQL of its own, reads a table or a column the model does not offer, or changes data is a hole, and we want to know.
- **A model is trusted.** Its expressions are SQL, written by somebody with access to the database. Do not load a model from a stranger. An imported OSI document is checked as untrusted input.
- **The data is not trusted**: texts in a table may hold instructions for an assistant. They are given to it as data; an assistant should be told the same.
- **The connection is the last wall.** Give the engine a role that can only read the model's tables, with a time limit of the database's own.
- `--allow-sql` of the MCP server lets an assistant send SQL to be compared with a measure. It is off unless you ask for it.
- The PostgreSQL endpoint listens on 127.0.0.1 and has no encryption. Put it behind something that has before you open it to a network.

What was attacked, how, and what came of it: [docs/design/security.md](docs/design/security.md).
