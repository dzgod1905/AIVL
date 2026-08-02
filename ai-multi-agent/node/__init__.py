"""Node units, split into category subpackages.

  node/
    base.py            BaseNode: shared envelope + done/re-ask logic
    _template.py       inert skeleton to copy for a new tool
    registry.py        node class -> celery task + category grouping
    ai_agent/          category "ai_agent": prompt runners
    parser/            category "parser": code tools that parse data

Each unit is a BaseNode subclass listed in registry._NODES; the registry turns it
into a Celery task named node.<unitId>, routed to queue:<unitId>.
"""
