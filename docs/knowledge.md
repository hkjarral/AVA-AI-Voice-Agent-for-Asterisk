# Give an Agent business knowledge

Use **Core Configuration → Knowledge** to maintain hours, prices, policies and other material an Agent can quote to callers. Open **Agents**, edit an Agent, then select its **Knowledge folders** in the tool picker. Selecting no folders leaves knowledge search off for that Agent. Saving the folder selection takes effect on the next new call. A call already in progress keeps the folders assigned when it started. The engine can stay running. A viewer with configuration-read access can inspect notes and test questions. An administrator can change the vault and Agent grants.

## What the project measured

Knowledge ships enabled. A new Agent can use it once you select its Knowledge folders. In a test using OpenAI `gpt-6-luna`, Knowledge found the expected passage for 87 of 99 answerable questions (88%, below the 90% target). The Agent stated an unsupported fact on 0 of 23 unanswerable questions. Everyday caller wording accounted for many misses. Add that wording to a note’s aliases and use **Test a question** to check the result. Google was attempted. The two newest Flash models tried did not answer, and the third reached the test key’s rate limit. The project has a release measurement for OpenAI only. Other supported providers remain available.

## Storage on the AVA host

Knowledge is supported on the Linux Docker Compose installation. Admin and the engine must see the same host `./data` directory mounted at `/app/data`. Admin writes the notes and index there. The engine reads them during calls. The Knowledge location is fixed in this release.

On a fresh native installation without that mount, Admin waits to start the scanner and refuses vault writes. Calls still work. An Agent with no accessible assigned folder has no Knowledge tool. If you see a mount warning, check that both Compose services mount the same data directory before adding notes.

A remount can change the vault's device number. Admin accepts that change only when the directory inode and the vault's identity marker still match the private record. Before the first marker is written, interrupted setup can resume only on the original device and inode. Keep these files private. Never copy or edit the marker to authorize another folder. If the identity check fails, reconnect the original mount or follow the [reviewed recovery procedure](knowledge-restore.md).

## Write and organize notes

The default Compose installation stores Markdown in `./data/knowledge/vault/` on the host. Open that folder directly in a Markdown editor such as Obsidian. Root-level notes belong to **General**. One named subfolder is supported. Use visible file and folder names with letters, decimal digits, spaces, dots, dashes and underscores. Each filename component can contain up to 80 characters. Write UTF-8 Markdown notes up to 512 KiB, including front matter.

Use short headings and state the subject with its value. Keep column headers on tables, particularly price lists. AVA splits long notes into passages and carries the headings and table labels along. The following note would live at `Desk/Opening hours.md`:

```markdown
---
source: Front desk handbook
effective: 2026-11-01
---
# Opening hours
The collection desk opens at nine on weekdays.
```

`source` is the human-readable source label. `effective` is an optional ISO calendar date. A note without a source label uses its title. The editor displays parsing and table warnings. Custom or malformed front matter can be edited in the Markdown field. The scanner checks for outside edits every five seconds. An hourly full hash or an administrator-triggered rebuild also detects edits that kept the same file size and modification time. Edits made outside AVA do not update the searchable passages until Admin finishes its next scan, so calls can still receive the previously indexed text in the meantime. The five-second wait starts after the preceding scan finishes; a large scan, unavailable storage or stopped Admin can delay an update. To refresh immediately, an administrator can open Knowledge and select **Rebuild index**, wait for it to finish, then use **Test a question** to check the new text. If a save conflicts, compare your draft with the disk version. Inspect any recovered copies before acknowledging one.

A note can teach the Agent the names callers use. Add an optional list of up to 32 short phrases to Markdown front matter. The phrases are searched with each passage in that note; the answer and source still come from the note's actual text.

```yaml
---
aliases: [stitching jig, binding stand]
---
```

Search matches spoken English numbers, common units and inflected words to their written forms, for example `sixteen millimetres` and `16 mm`. Hyphenated terms match both their parts and their joined spelling. English Snowball stemming applies to Latin words normalized to ASCII. Other scripts retain Unicode word matching and accent normalization; language-specific stemming, word segmentation and translation are unavailable. For an unfamiliar name, add a caller's wording to the note aliases. The Agent is instructed to search with two to five key words and to try other wording after a miss, up to three lookups before offering a transfer or taking a message.

Use the folder arrows to set precedence. Lexical search selects up to five passages from the Agent's grant. A top score of at least 0.54 opens a match. Other lexical passages need at least 0.38. An explicit, in-scope Markdown or wiki link may supply one related note, with its referring source shown. Results are presented in folder precedence order, followed by effective date and relevance. If two sources disagree, the Agent is instructed to prefer the first returned source and identify it.

A result can use the right topic and still have the wrong size or service. For example, a question about medium pizzas can find rows for large and small pizzas when the medium row is missing. Verify that the passage includes the requested size before quoting its price. Use **Test a question** to find gaps in your notes. A related note reached through an explicit link can contribute its first passage even when that passage alone would score below the match threshold. Only notes in the Agent’s permitted folders can contribute.

## Import a document

[Follow the numbered document import and search checks](knowledge-upload.md).

Choose **Upload a file**, review the converted note text and its page, sheet or row attribution, then use **Accept note** or **Discard upload**. You can change the title, destination folder, source label, date and text before acceptance. Only accepted notes enter search. Pending uploads expire after seven days. The source file of an accepted upload is retained in a hidden originals directory.

| Input | What to check in the preview |
| --- | --- |
| UTF-8 text or Markdown | Headings and paragraphs. |
| CSV | Named, unique column headers and consistent row widths. The preview shows row numbers and column labels. |
| Text PDF | Page attribution and table extraction. Image-only scans require transcription or a text PDF. |
| DOCX | Converted paragraphs and table structure. Save older binary Word files as DOCX first. |
| XLSX | Sheet and row attribution, merged headings and saved formula values. Missing cached values appear blank. |

The upload limit is 20 MiB. Office archives may contain up to 5,000 entries and 200 MiB of declared uncompressed data. The converted note must fit within 512 KiB. A spreadsheet may contain up to 100 worksheets, 50,000 rows per sheet and 1,024 columns per row. Before showing the file picker, Admin checks the actual isolated reader. File import requires Linux 5.13 or later with Landlock enabled, including for plain text uploads. On hosts such as stock CentOS 7, choose **New note** and paste the text, or move Admin to a supported Linux host. AVA does not perform OCR, recalculate spreadsheet formulas or fetch linked material during conversion.

## Verify a caller's sources

Under **Test a question**, choose a specific Agent to use its granted folders, or select folders directly. Results show the passage, source label, note, section, effective date, score and linked source when applicable. Expand **Skipped passages** to see why other candidates did not enter the result. After a miss, the Agent can try another wording. After three unsuccessful lookups, it should offer a transfer or a message. The inspector retrieves evidence locally and makes no model call. The live Agent uses the returned evidence to compose its spoken answer.

Hosted ElevenLabs Agents require an explicit local prompt on the AVA Agent and a predeclared client tool in the ElevenLabs dashboard. Follow the [provider setup guide](Provider-ElevenLabs-Setup.md#knowledge-search).

## If the engine image cannot search

A source update without rebuilding the engine image can leave Knowledge’s retrieval dependency missing. Calls can continue, but Agents with assigned Knowledge folders are not given a search tool. On prompt-capable paths they are told that reference notes are unavailable and must not answer business-fact questions from general knowledge; they should offer a transfer or take a message. Agents without a Knowledge grant receive no added restriction.

The engine logs one startup warning. When an active Agent has Knowledge assigned, **Home → System** and **Connection Check** show the same repair. From the AVA installation directory, when no calls are active, run:

```sh
docker compose up -d --build ai_engine
```

Then run Connection Check again. Recreating the container without rebuilding does not add the missing dependency.

A dashboard-owned ElevenLabs persona without an explicit local AVA prompt cannot receive this protective instruction. AVA preserves that persona instead of overriding it; Knowledge remains unsupported there. Home explains this limitation. Complete the local-prompt and dashboard setup in the [ElevenLabs guide](elevenlabs-knowledge.md), and do not rely on that path to answer from reference notes until the setup and rebuild are verified.

## Back up or restore the vault

Configuration export displays the eligible Markdown file count and uncompressed size. A confidential ZIP normally includes the notes and folder order. A large vault can be left out explicitly. History, original uploads, pending files and identity keys stay on the installation. Configuration import preserves the installed vault. To recover notes separately, follow the [host extraction and adoption procedure](knowledge-restore.md). The administrator reviews the mounted folder's note count and approves it before AVA indexes the replacement.
