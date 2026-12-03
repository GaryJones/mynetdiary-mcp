# mynetdiary-mcp

A local MCP server that lets Claude download your MyNetDiary reports as Excel
files, so you no longer have to sign in and export them by hand.

Unofficial and not affiliated with MyNetDiary. It makes the same web requests
your browser makes when you click "Export to Excel spreadsheet". Use it only
with your own account.

## What you need

- A Mac with the [Claude desktop app](https://claude.ai/download).
- A MyNetDiary Premium membership. Excel export is a Premium feature.
- A MyNetDiary account you sign in to with an email and password. Sign in
  with Google or Apple is not supported.
- Apple's Command Line Tools, which provide Python and git. Setup checks for
  them and installs them if needed.

## Setup with Claude

Say this to Claude in the desktop app, with your own email:

> Set up the MyNetDiary MCP server from
> https://github.com/GaryJones/mynetdiary-mcp. My MyNetDiary email is
> you@example.com.

You do one thing yourself: type your MyNetDiary password into Terminal once,
when Claude asks. The password goes into the macOS Keychain. Claude never
sees it.

## Instructions for Claude

You are setting this server up on someone's Mac. They may not be a developer.
Follow the steps in order.

Rules:

- Ask the person for one thing only: the email address they sign in to
  MyNetDiary with.
- Never ask for, accept or type their password. If they offer it in chat, tell
  them not to share it and carry on with step 3.
- Do not open, print or hand-edit `claude_desktop_config.json`. It can hold
  credentials for other servers. `configure.py` makes the change for you.
- Do not repeat a failed sign-in. MyNetDiary locks an account for about 30
  minutes after several failures.
- If you cannot run commands on this Mac, give the person each command to
  paste into Terminal (Applications > Utilities > Terminal), one at a time,
  and ask them what it printed.

Replace `EMAIL` below with the person's email address.

1. **Check for Apple's Command Line Tools.**

       xcode-select -p

   If it prints a folder path, go to step 2. If it prints an error, run
   `xcode-select --install`, ask the person to click Install in the window
   that appears, and wait for it to finish. This can take 10 minutes or more.
   Run the check again before continuing.

2. **Download the server.**

       git clone https://github.com/GaryJones/mynetdiary-mcp.git ~/.mynetdiary-mcp

   If the folder already exists, update it instead:
   `git -C ~/.mynetdiary-mcp pull`

3. **Ask the person to store their password.** They run this in Terminal
   themselves:

       security add-generic-password -U -s mynetdiary-mcp -a EMAIL -w

   Terminal asks for the password twice. Nothing appears as they type. Wait
   until they tell you it is done.

4. **Configure the Claude desktop app.**

       /usr/bin/python3 ~/.mynetdiary-mcp/configure.py EMAIL

   This checks the Keychain entry, signs in to MyNetDiary once to prove the
   details work, then adds the server to Claude's config after saving a
   backup. Expect four numbered lines and then `Done.`

   If it prints `Stopped:`, read the message and see Troubleshooting below.
   Nothing was changed after the step that failed.

5. **Ask the person to quit Claude completely (Cmd+Q) and open it again.**
   Closing the window is not enough.

6. **Check it works.** In a new chat, call the `check_connection` tool, then
   `download_report` with no arguments. Tell the person where the file was
   saved. If macOS asks whether Claude may access the Downloads folder, they
   should allow it.

### Troubleshooting

| Message | What to do |
|---|---|
| `No Keychain entry for …` | Step 3 was skipped, or used a different email. Ask the person to run the command it prints. |
| `MyNetDiary rejected the email or password` | Ask the person to confirm the email, then repeat step 3 to re-enter the password. Run step 4 once more. If it fails again, stop and wait 30 minutes. |
| `This account signs in with Google` | Not supported. The person can set a password in MyNetDiary's account settings and try again. |
| `temporarily locked` | Wait about 30 minutes before running step 4 again. |
| `Expected an Excel file but got something else` | The account probably has no Premium membership, or the site has changed. |
| `settings folder was not found` | The Claude desktop app is not installed, or has never been opened. |
| The tools do not appear after restarting | Run step 4 again and check it says `unchanged`. Then make sure Claude was quit with Cmd+Q, not just closed. |

## Tools

| Tool | What it does |
|---|---|
| `download_report` | Saves a multi-day report for any date range up to a year and returns the file path. With no arguments: the food report for the last 7 days including today. |
| `download_year_export` | Saves the whole-year Data Export workbook. Not yet tested against the live site. |
| `check_connection` | Signs in and reports whether it worked. Downloads nothing. |

`download_report` arguments, all optional:

| Argument | Values | Default |
|---|---|---|
| `start_date`, `end_date` | `YYYY-MM-DD` | last 7 days including today |
| `report` | `food`, `daily_summary`, `exercise`, `measurements`, `notes` | `food` |
| `nutrients` | `tracked`, `all` | `tracked` |
| `filename` | a file name | the site's own name |
| `overwrite` | `true`, `false` | `true` |

Files are saved to `~/Downloads` under the site's own file name
(`Report - nutrition.xls` for the food report), replacing any existing copy.

## Manual setup

If you would rather edit the config yourself, store the password as in step 3
above, then add this inside `mcpServers` in `claude_desktop_config.json`
(Settings > Developer > Edit Config) and restart the app:

    "mynetdiary": {
      "command": "/usr/bin/python3",
      "args": ["/absolute/path/to/mynetdiary-mcp/server.py"],
      "env": {
        "MYNETDIARY_EMAIL": "you@example.com",
        "MYNETDIARY_DOWNLOAD_DIR": "/Users/YOU/Downloads"
      }
    }

`MYNETDIARY_USER_AGENT` is an optional override for the User-Agent header.

## How it works

1. `POST /muiSignIn.do` with the email and the Keychain password.
2. `POST /reportRefresh.do` selects the report and dates in the server session.
3. `GET /MyNetDiaryReport.xls` downloads whatever step 2 selected.

The session is kept in memory only. If it expires, the server signs in again
once. `server.py` is a single file that needs Python 3.9 or later and nothing
else.

## Safety

- The password is read from the Keychain at sign-in. It is never logged,
  written to disk or returned by a tool.
- After two rejected sign-ins the server stops trying until it is restarted.
- Files are only ever written inside the download folder.
- `configure.py` backs up Claude's config before changing it, changes one
  entry and prints none of the others.

## Caveats

- These are undocumented endpoints. A change to the MyNetDiary site can break
  this without notice.
- MyNetDiary's terms of use restrict automated and reverse-engineered access.
  Read them and decide for yourself whether this use is acceptable.
- Weekly Summary has no Excel export on the site, so it is not offered here.
- macOS only.

## Tests

    python3 -m unittest test_server test_configure

They run against a local mock of the site. No network or Keychain is needed.

## Licence

MIT. See `LICENSE`.
