"""Features of this fork that clients (e.g. the MCP server) can detect via GET /api/server-settings/current/ -> ``features``.

Upstream Tandoor has no ``features`` field, so a missing field means "none of these". Add a name when a feature's API exists,
never rename one (clients test for exact names).
"""
FORK_FEATURES = (
    'food-availability',        # food_in_stock / substitute_in_stock fields, GET /api/food/{id}/availability/
    'recipe-availability',      # GET /api/recipe/{id}/availability/, GET /api/recipe/availability/?ids=
    'shopping-preview',         # POST /api/recipe/shopping-preview/
    'stock-reservations',       # /api/stock-reservation/, POST /api/shopping-list-recipe/{id}/reserve/
    'finish-cooking',           # POST /api/recipe/{id}/finish/
    'recipe-shopping-stock',    # PUT /api/recipe/{id}/shopping/ with consider_stock, shopping_lists, substitutions
)
