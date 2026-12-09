# Files

A file the browser or the server makes is in one of four places, and only Files
lasts. Each place is a folder, read by its index: `_index.md` is a line per file,
its `uri` and a link that opens in a browser; `_index.json` has the same rows as
JSON.

| Place | Index | Lasts |
|---|---|---|
| Files: prints, and every file you keep | `workspace://files/_index.md` | until a person deletes it |
| Screenshots not kept yet | `workspace://files/screenshots/_index.md` | until kept or cleared |
| Recordings not kept yet | `workspace://files/recordings/_index.md` | until kept or cleared |
| Downloads: what the browser downloaded | `session://downloads/_index.md`, `session://<name>/downloads/_index.md` in a named session | until the browser ends |

A server started with no `DATA_DIR` has Downloads only: keeping, prints and
saved screenshots are refused with a sentence that says so.

## Keeping a file

```
keep_file(uri="session://downloads/report.csv")
→ {"kept": true, "uri": "workspace://files/report.csv", "name": "report.csv", "size": 2048, ...}
```

- A screenshot or a recording moves out of its folder into Files, and lands as
  `name (1)` beside a file of the same name.
- A download is copied, and replaces a file of the same name in Files. The
  browser keeps its own copy until it ends.
- The result's `uri` is the file's address in Files, and the result carries no
  link.
- Keeping is one way: no tool deletes or clears a file. A person does that in
  the admin page.

## Giving a person a link

A person cannot see your tool results, so give them the `url`, or
`![](url)`; it opens without a token. A server with no public address returns a
relative link: put the address you reached the server on in front of it.

- For a kept file, take the link from its line in `workspace://files/_index.md`,
  the index `keep_file`'s `uri` is in. Reading a kept file's `uri` returns the
  file itself, not a link, unless it is a video.
- A download's own link, from `session://downloads/_index.md`, opens only while
  its browser lives. Keep the file and give the person the link from Files, above
  all when you are about to call `end_browser`.
- A link opens for an hour by default. Read the index again for a fresh one.

## Ending a session

`end_browser()` quits the browser and keeps the workspace: its settings and its
page, so `open_session()` later returns there. The browser's downloads
(`session://downloads/_index.md`, or `session://<name>/downloads/_index.md`) go
with it, so `keep_file` what you need first.
Screenshots and prints are in the workspace's files from the moment they are
taken.

`open_session(record=true)` films the browser until it ends. The video appears
in `workspace://files/recordings/_index.md` shortly after; `keep_file` it to keep it.
Ask for a recording only when a person will watch it.

## Prints

```
print(format="pdf", background=true, filename="invoice")
→ file: {name: "invoice.pdf", url: "https://…/kept/…?exp=…&sig=…"}
```

`print` keeps the file in Files and returns its link, with no image for you.

## Uploading a file

```
upload_file(selector={"xpath": "//input[@type='file']"}, text='{"rows": 3}', filename="data.json")
```

Send content you wrote as `text`, unencoded. A file on the server's own disk
cannot be uploaded; a file the workspace has goes by the URI its index lists, as
`file`. The result has the `filename` and `bytes`
attached.
