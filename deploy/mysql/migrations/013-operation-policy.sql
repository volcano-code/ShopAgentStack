-- An existing confirmation cannot be retroactively associated with today's policies.
-- Keep historical receipts and leave legacy pending operations unbound.
CREATE TABLE IF NOT EXISTS shop_agent_stack_operation_policy (
  operation_id CHAR(36) PRIMARY KEY,
  policy_epoch BIGINT NOT NULL,
  next_transition_us BIGINT NULL,
  FOREIGN KEY (operation_id) REFERENCES shop_agent_stack_operation(id) ON DELETE CASCADE
);
