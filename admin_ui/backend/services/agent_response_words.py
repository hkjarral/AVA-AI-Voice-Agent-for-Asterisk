"""Trusted operator wording. Never use model prose for permissions or refusals."""

REFUSALS = {
    'disabled': "That action is disabled. Open AVA Bot Actions in Admin to review its switch.",
    'approver_required': "This chat cannot approve that operation. Ask a linked administrator with permission to prepare and confirm it in their direct chat.",
    'not_found': "AVA could not find that target. Ask me to list the available targets.",
    'target_not_found': "AVA could not find that target. Ask me to list the available targets.",
    'not_proposable': "AVA cannot change that target from chat. Ask me to list the targets I can change.",
    'forbidden': "Your current chat permissions do not allow that operation. Ask me what I can do here.",
    'profile_check_required': ("This model needs a new check after the assistant update. 1. Finish updating Admin UI and AI Engine. "
        "2. Open Providers → Ask AVA and keep your selected model. 3. Click Check this model. "
        "Configuration proposals stay off until it passes; read-only answers remain available."),
    'proposals_disabled': "Configuration proposals are disabled. Open Admin to review the configuration.",
    'secret_in_proposal': "AVA cannot put credentials in a chat proposal. Set them in Admin.",
    'missing_reason': "This change needs a reason. Tell me why you want to make it.",
    'invalid_engine': "That engine selection is invalid. Ask me to list the available engines.",
    'invalid_tool': "That tool selection is invalid. Ask me to list the available tools.",
    'unknown_engine': "AVA could not find that engine. Ask me to list the available engines.",
    'unknown_tool': "AVA could not find that tool. Ask me to list the available tools.",
    'invalid_value': "That value is invalid. Open Admin to review the supported values.",
    'no_changes': "Those settings already have the requested values. Nothing was changed.",
    'superseded': "This request has been replaced. Review the latest request.",
    'proposal_limit': "There are too many pending proposals. Review or cancel an existing proposal first.",
}


def refusal_sentence(code):
    return REFUSALS.get(code)


_GRANT_WORDS = (
    ('calls.read', "I can read call history and call statistics."),
    ('calls.content', "I can read permitted call content."),
    ('config.read', "I can read configuration."),
    ('config.approve', "You can confirm supported changes with an approval card in this chat."),
    ('outbound.call', "I can prepare permitted outbound calls for confirmation."),
)


def self_description(principal):
    # The boundary supplies a freshly resolved principal. has() intersects the
    # sender's grants with this chat's ceiling and delegation grants.
    if getattr(principal, 'audience', None) == 'counts':
        # calls.read/config.read are necessary but do not admit individual call
        # or roster/configuration reads in this audience. Describe that ceiling.
        sentences = []
        if principal.has('calls.read'):
            sentences.append("I can read aggregate call statistics and active-call counts.")
        if principal.has('config.read'):
            sentences.append("I can read permitted system status and configuration counts.")
    else:
        sentences = [text for grant, text in _GRANT_WORDS if principal.has(grant)]
    if getattr(principal, 'group_id', None):
        sentences.insert(0, "My access here follows this group's permissions and your current grants.")
    if (getattr(principal, 'audience', None) != 'counts' and
            principal.has('config.read') and not principal.has('config.approve')):
        sentences.append("Ask a linked administrator with configuration approval permission to prepare and confirm configuration changes in their direct chat.")
    return ' '.join(sentences) or "I have no granted operations in this chat."
