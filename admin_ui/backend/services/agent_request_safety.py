"""Core-owned immutable per-turn intent. No user-text matching confers authority."""
from services import agent_store, agent_turns

PROPOSALS = frozenset({'propose_agent_create', 'propose_agent_update', 'propose_setting_change'})


def valid_intent(value):
    from services.chat_actions import ACTIONS
    return value == 'read' or (isinstance(value, str) and value.startswith('action:')
                               and value[7:] in set(ACTIONS) | PROPOSALS)


def freeze(turn, declaration=None, *, wrap_up=False):
    """Freeze before the first handler can expose data. Old/malformed declarations are read-safe.

    A later request cannot elevate the value, including concurrent calls or a retry.
    Wrap-up is monotonic too: once entered, this turn can never prepare a write.
    """
    with agent_store.store().transaction() as db:
        row = db.execute('SELECT state,declared_intent,rounds,tool_calls FROM agent_turns WHERE turn_id=?', (turn.turn_id,)).fetchone()
        if row is None or row['state'] not in agent_store.LIVE_TURN:
            raise agent_turns.Stale()
        value = declaration if valid_intent(declaration) and row['rounds'] < agent_turns.TURN_ROUNDS and row['tool_calls'] == 0 else 'read'
        db.execute('UPDATE agent_turns SET declared_intent=coalesce(declared_intent,?),wrap_up=max(wrap_up,?) WHERE turn_id=?',
                   (value, int(wrap_up), turn.turn_id))


def requested(turn, name, args=None):
    rows = agent_store.read('SELECT declared_intent,wrap_up,rounds,tool_calls FROM agent_turns WHERE turn_id=?', (turn.turn_id,))
    if not rows:
        return False
    row=rows[0]
    if row['wrap_up'] or row['rounds'] >= agent_turns.TURN_ROUNDS or row['tool_calls'] >= agent_turns.TURN_TOOL_CALLS:
        return False
    # Turn allowances alone do not authorize the final round of an older topic.
    # Use Core's persisted investigation accounting, never only harness flags.
    from services import agent_routing
    budget={**agent_turns.DEFAULT_BUDGET,**agent_routing.agent_config().get('budget',{})}
    if any(value<=0 for value in agent_turns.remaining(turn,budget).values()):
        return False
    classes={name}
    if name=='proposal.apply' and isinstance(args,dict) and isinstance(args.get('id'),str):
        from assistant import proposals
        proposal=proposals.get(args['id'])
        if proposal is not None:
            tool={'agent_create':'propose_agent_create','agent_update':'propose_agent_update','setting_change':'propose_setting_change'}.get(proposal['kind'])
            if tool:
                classes.add(tool)
    return row['declared_intent'] in {'action:' + value for value in classes}
