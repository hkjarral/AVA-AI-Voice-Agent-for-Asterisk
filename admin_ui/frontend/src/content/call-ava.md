Checked on November 24, 2026 against AVA's phone settings, keypad handler and loaded-route verification. Choose a quiet time to test from an authorized internal telephone.

1. Sign into AVA as an administrator and open **System → Asterisk → Call AVA**.
2. Choose **Voice engine**. The default uses your default Agent's voice engine. If the page identifies an unsupported hosted engine, select an available supported option.
3. In **Allowed extensions**, enter the internal extensions permitted to use this feature, separated by commas, if you want that restriction. Leaving this field empty permits any caller who reaches this route to try the PIN.
4. Turn on **Enable Call AVA**.
5. Select **Save phone settings**.
6. If there is no assigned number, select **Add an extension for Call AVA**. Choose an unused internal number on your PBX, the phone system that routes your extensions.
7. Select **Preview changes**. Confirm the proposed extension and route are the ones you intend.
8. If the preview offers automatic setup, review its file changes and consent controls before selecting **Apply changes**. If it offers guided setup, have the PBX administrator follow that panel's steps on the designated PBX and use **Verify** there.
9. Check the saved extension shown under **Call AVA**. On a manually configured PBX, have its administrator verify the internal route and give you the confirmed extension.
10. Select **Show PIN** in private. Keep the six-digit PIN in your approved password manager. Select **Hide PIN** afterward; keep it out of chats, screenshots and call notes.
11. From an authorized internal telephone, dial the confirmed extension.
12. Wait for the PIN prompt. On the telephone keypad enter the six digits and press the **#** (pound key). Keep the digits private; speaking them aloud does not enter them.
13. Ask **How many calls are active?** Once AVA admits the call, a spoken answer or a spoken unavailable status confirms the voice session. Hang up when finished.

**If it doesn't work**

- **No prompt or a different destination answers:** hang up and ask the PBX administrator to verify the internal number and loaded route. Recheck the preview before changing an assigned extension.
- **PIN refused:** check the extension is permitted and ask the administrator to check the current PIN privately. Stop retrying if **Call AVA** shows a lock. The administrator can inspect that extension's lock and use **Clear lock** if appropriate.
- **Pairing or audio unavailable:** in **Call AVA** read the displayed reason. Check that Admin and the engine are on the supported same-host layout and the selected voice engine is available. Use the connection check to distinguish a route that answered from two-way audio working.
