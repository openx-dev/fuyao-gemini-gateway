-- Manually pre-provisioned public OAuth clients for MCP clients that cannot
-- perform Dynamic Client Registration (Gemini "Advanced features" path).
-- The operator copies the client redirect URL into the gateway, receives a
-- client_id, and pastes it back into the client. Client secret stays blank.
-- candidate style table for manually registered web clients.
CREATE TABLE IF NOT EXISTS oauth_manual_clients(
    client_id    TEXT PRIMARY KEY,
    client_name  TEXT NOT NULL,
    redirect_uri TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    revoked_at   TEXT
);
