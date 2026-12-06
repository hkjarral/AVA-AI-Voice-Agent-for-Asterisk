Checked November 24, 2026 against the FreePBX 17 setup guide and AVA controls. Make PBX changes on the Asterisk server named in AVA. Ask your PBX administrator to do the server steps if you do not manage that server.

#### FreePBX

1. Have your PBX administrator save a current backup before editing the call routing files.
2. If AVA already shows a working connection, keep that login and continue at step 7. Otherwise open **Settings → Asterisk REST Interface Users** in FreePBX. This screen controls which applications can talk to Asterisk.
3. Select **+ Add User**. Choose a new name for AVA under **User Name**.
4. Generate a long unique password in your password manager. Paste it in **User Password**. Keep it private.
5. Set **Read Only** to **No** so AVA can handle calls.
6. Save the user and select **Apply Config** in FreePBX.
7. Open **Admin → Config Edit → Asterisk Custom Configuration Files**. Choose the custom dialplan file named in AVA below. A dialplan tells the PBX where to send a call.
8. Look for each section name in the route text before pasting it. If a name already belongs to another route, stop and have the PBX administrator compare the routes.
9. Paste the missing AVA routes into the custom file, preserving the entries already there. Save the file.
10. When the PBX administrator confirms it is safe to reload, select **Apply Config**. Continue with the AVA checks below.

#### Plain Asterisk

1. Have the PBX administrator open the detected configuration directory on the PBX and back up the files AVA lists below.
2. If AVA needs a login, have the administrator create a dedicated read-write ARI user in the protected custom file shown below. ARI is the interface AVA uses to handle calls. Save a new password in a password manager. Lines beginning with a semicolon are comments and do not create a user.
3. In the custom dialplan file shown below, check whether any proposed section name already exists. Have the administrator resolve a name collision before adding anything.
4. Add the missing route text. Preserve the other sections in the file.
5. Check each main file for the include line AVA shows. Add the line once if it is missing. An include makes Asterisk load the named custom file.
6. Have the administrator reload any changed ARI configuration using the site's normal procedure. For dialplan changes, enter **dialplan reload** in the Asterisk console when it is safe to reload.
7. Return to AVA for the checks below.

#### Check from AVA

1. If you created a login, open the Asterisk step in the setup wizard. Enter the server address in **Asterisk Host** and the PBX user's name in **ARI Username**. Paste its password into **ARI Password**.
2. Select **Test Connection**. A successful result confirms AVA can reach Asterisk with that login. Save the connection settings in the wizard.
3. Return to **Guided setup** and select **Verify**. Read the result beside each connection check. A remote file AVA cannot inspect can still show “Not checked from here”.
4. If the connection is refused, check the saved Asterisk host, protocol and port against the PBX settings. If login is refused, check the dedicated PBX username and password. If the dialplan is missing, recheck the custom file, its include and the reload on the PBX.
