"""The Slack app manifest an operator pastes at api.slack.com/apps (Socket Mode, no public URL)."""
from services import business_profile

BOT_SCOPES = ["chat:write", "app_mentions:read", "im:history", "im:write", "users:read",
              "channels:read", "groups:read", "channels:history", "groups:history"]
BOT_EVENTS = ["message.im", "app_mention", "message.channels", "message.groups",
              "member_joined_channel", "member_left_channel", "channel_left"]


def manifest():
    name = business_profile.for_assistant().bot_name or "AVA"
    # Slack limits the app and bot display names to 35 characters.
    short = name[:35]
    return {
        "display_name": name,
        "manifest": {
            "display_information": {"name": short, "description": "An assistant for this phone system."},
            "features": {
                "app_home": {"home_tab_enabled": False, "messages_tab_enabled": True,
                             "messages_tab_read_only_enabled": False},
                "bot_user": {"display_name": short, "always_online": True},
            },
            "oauth_config": {"scopes": {"bot": BOT_SCOPES}},
            "settings": {
                "event_subscriptions": {"bot_events": BOT_EVENTS},
                "interactivity": {"is_enabled": True},
                "org_deploy_enabled": False,
                "socket_mode_enabled": True,
                "token_rotation_enabled": False,
            },
        },
    }
