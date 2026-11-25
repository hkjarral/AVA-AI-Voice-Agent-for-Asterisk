# AVA Bot operator guide

An administrator connects a chat service in **AVA Bot → Channels**. Each operator then links their own chat account. Chat services store the messages that pass through them. Use a direct conversation when linking an account.

## Create and connect a Telegram bot

Checked on November 24, 2026 against Telegram's published instructions and the AVA controls.

1. Open Telegram on your phone or computer.
2. Open the verified [BotFather account](https://t.me/BotFather). Check that its username is **@BotFather** and its name has the verification badge.
3. Tap **Start** if this is your first conversation with BotFather.
4. Send `/newbot` to BotFather.
5. Reply with the display name people should see, such as **Front Desk Assistant**.
6. Reply with a unique username ending in **bot**. Use letters, numbers or underscores. If BotFather says it is taken, choose another username.
7. Save the token from BotFather's reply in your password manager. The token is your bot's password. Keep it private, including in screenshots.
8. In AVA, paste the token into **Telegram bot token** in the setup wizard or under **AVA Bot → Channels → Telegram**.
9. Turn on **Enable Telegram**.
10. Select **Save Telegram settings**.
11. Open **My Chat** using your named AVA account. In the wizard this panel appears below the Telegram settings.
12. Choose **Telegram** under **Chat app**.
13. Select **Create linking code**.
14. Select **Link in Telegram** to open your bot's direct conversation. The link contains your private one-time code.
15. Press **Start** in Telegram. Look for **Your AVA account is linked.**
16. In the wizard or under **AVA Bot → Overview**, select **Test chat in Telegram**.
17. Press **Start** in the direct conversation. A reply with today's call count confirms AVA received and answered your message. In the wizard, **Your Telegram reply was delivered** confirms delivery.

**If it doesn't work**

- If there is no connection, check that you copied the whole token, turn on **Enable Telegram**, and select **Save Telegram settings**. For a saved token, select **Reconnect Telegram**.
- If the code expired, select **Create linking code** again and use its new link within ten minutes. Keep the code in your direct conversation.
- If the test link is missing, check **AVA Bot → Overview** for **Telegram · ready**. If the optional service is offline, use **Retry optional installation**, then **Refresh bot status**.

[Telegram's BotFather guide](https://core.telegram.org/bots/tutorial#obtain-your-bot-token) · [Telegram bot names and usernames](https://core.telegram.org/bots/features#creating-a-new-bot)
