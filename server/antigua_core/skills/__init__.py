"""Voice handlers, one module per skill.

A handler takes a :class:`antigua_core.turn.Turn` and answers with
``turn.speak()``, ``turn.ask()`` or ``turn.dismiss()``, or returns None to let
the next route try. ``pipeline.HANDLERS`` maps each route from ``classify()``
to its handler. What a skill knows (stores, providers, parsing) stays in its
own module and in ``intents/``; a handler here only turns a request into a
reply.
"""
