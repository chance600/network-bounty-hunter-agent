"""Network Bounty Hunter Agent package.

Import `app.agent` only after choosing a runtime. With `NBH_OFFLINE=1` the
module loads local tools and fixture contacts and does not touch Google
auth. Without that variable, importing `app.agent` still tries to build the
live Vertex agent.

`Need` and `OpportunitySummary` were previously re-exported here but are not
defined on `app.models`, so this package no longer imports them at load.
"""
