# The database password lives only in the RDS-managed secret (aws_db_instance.main.master_user_secret).
# This secret holds the API's bearer-token digest table (sha256 digests, JSON), whose VALUE is put
# by hand after apply (see HANDOVER.md). Terraform creates the container, never the value.
resource "aws_secretsmanager_secret" "api_tokens" {
  name                    = "order-voice/api-tokens"
  description             = "ORDER_VOICE_API_TOKENS digest table for the API"
  recovery_window_in_days = 0 # delete immediately on destroy so a re-apply can reuse the name
}
