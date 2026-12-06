Checked on November 24, 2026 against the AVA browser test and published browser microphone controls.

### Open a secure AVA address

1. Ask your AVA administrator for the installation's private HTTPS address. HTTPS encrypts the connection and lets a browser ask for microphone permission.
2. Open that address on the computer with your microphone. Make sure the browser shows no certificate warning.
3. If the site already opens over trusted HTTPS, continue to **Check your microphone**. If it opens over plain HTTP, ask the host administrator for a private HTTPS address or an approved local tunnel.

**For the administrator using an existing protected Caddy site**

1. Confirm this AVA hostname has a trusted certificate and access is limited to the operator network. Keep the existing site authentication.
2. In the AVA deployment's private environment file, set `UVICORN_HOST=127.0.0.1` for a same-host proxy, then recreate Admin using the installation's normal update process. Check the backend is reachable only from the intended proxy.
3. In the existing AVA site block in `/etc/caddy/Caddyfile`, set the upstream line to `reverse_proxy 127.0.0.1:3003` (substitute the actual Admin port). Caddy forwards HTTPS and supports the browser's two-way audio connection. Keep the incoming host and allow the path `/api/agents/`.
4. Run `sudo caddy validate --config /etc/caddy/Caddyfile`. Correct any reported configuration error before reloading.
5. Run `sudo caddy reload --config /etc/caddy/Caddyfile`. Open the private HTTPS address and confirm normal AVA sign-in works. Admin and the engine must share the supported host and loopback engine connection.

**For an operator using an approved local tunnel**

1. Ask the server administrator for your SSH login name, server address and Admin port. SSH is the encrypted connection used to reach the server privately.
2. On your own computer, open Terminal and run `ssh -N -L 127.0.0.1:8303:127.0.0.1:3003 USER@HOST`, replacing USER and HOST with those supplied values and 3003 if your Admin uses another port. Keep this window open.
3. Open `http://localhost:8303` on the same computer. A browser treats this local address as secure for microphone access. Close the tunnel with Control-C after the test.

### Check your microphone

1. Plug in headphones and the microphone you want to test.
2. In **Agents**, open the intended Agent's test and choose **Talk**.
3. Select **Start** when you are ready. This opens the selected voice engine for a short test.
4. In the browser's microphone prompt, choose **Allow** for this AVA site. Chrome may label the choice **Allow while visiting the site**.
5. Speak a short question. **Input level** should move as you speak.
6. Listen for a spoken response. The **Timing trace** shows when the test receives audio. A provider may also show simulated tool activity.
7. Select **Stop** to release the microphone.

**If it doesn't work**

- **Permission denied:** open the site controls beside the address bar, allow **Microphone** for this site, reload and select **Start** again. If your computer blocks the browser, allow microphone access for it in the computer's privacy settings.
- **No input level:** in your browser's microphone settings select the intended device. Check the headset's mute switch and restart the test.
- **Input level moves but there is no reply:** verify the output device and volume. Check the selected voice provider and that the proxy permits WebSockets. Use **Use typed test** when this provider offers text testing only.

[Chrome microphone controls](https://support.google.com/chrome/answer/2693767) · [Firefox microphone controls](https://support.mozilla.org/en-US/kb/how-manage-your-camera-and-microphone-permissions) · [Reverse proxy WebSocket support](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy)
