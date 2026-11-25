Checked on November 24, 2026 against the Knowledge import controls and document converter. An administrator can turn one local document into an editable knowledge note.

Before choosing a file, open **Knowledge → Import a document**. AVA checks whether the running Admin container can isolate a document reader. File import needs a Linux host kernel 5.13 or later with Landlock enabled and the packaged Admin security settings. Stock CentOS 7 lacks this feature. To add material immediately on an unsupported host, choose **New note**, type or paste the text, select its folder and save it. To enable file import, ask your system administrator to move Admin to a supported Linux host or upgrade the host kernel and rebuild Admin with its packaged settings. Select **Check again** after the change. The same check is included in installation preflight and the post-upgrade `agent check`.

1. Open the document on your computer. Confirm it contains material your Agents may use with callers. Remove passwords, personal records and content the intended audience should not receive.
2. Save a copy in a supported format: UTF-8 text, Markdown, CSV, DOCX, XLSX or a PDF with selectable text. Choose a file of about 20 MB or less (20,971,520 bytes maximum).
3. In AVA open **Knowledge → Import a document**.
4. Under **Upload a file**, choose the saved copy. AVA converts it and displays a preview.
5. Review the **Converted Markdown** and any warnings. Compare names, rows, headings and numbers with the original. Fix conversion mistakes here.
6. Enter a short, unique **Title**.
7. Choose the destination **Folder**. Agents assigned that folder can use the note once it is accepted and indexed.
8. Review **Source label** so operators can recognize the document. Add its **Effective date** when known.
9. Select **Accept note**. Look for the new title in the folder and open it to confirm the stored text.
10. Under **Test a question**, enter a question whose answer is in the note.
11. Under **Search as**, choose **Selected folders**, then choose the note's folder.
12. Select **Test question**. Look for a matching passage with the expected title and source. This check runs locally.

**If it doesn't work**

- If AVA refuses a scan, select text in the original PDF. If nothing can be selected, ask the document owner for a text-based original or an approved transcription.
- If the upload is too large, split it into smaller documents at natural section boundaries. If the title already exists, use a distinct title.
- If the preview has the wrong values, correct **Converted Markdown** or select **Discard upload** and prepare a new copy. If search finds no passage, check the selected folder, the saved note and its indexing status before trying terms used in the note.
