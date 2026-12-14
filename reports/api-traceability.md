# API traceability report

Generated from the running application by `devtools/trace_api.py`; regenerate after changes.

Global middleware: (none beyond FastAPI defaults). Authentication: `praxis.api.dependencies.current_principal` (X-API-Key or Bearer -> `api_keys` lookup) when `auth_enabled`; permission checks via `require(...)` write an `audit_log` row either way.

Limits: dispatch through registries (a skill's `run`, a connector resolved by name) is reported at the dispatch point. The WebSocket and mounted `/code` app are listed; `/code` is traced in praxis/runtime/README.md.

## Endpoints

### GET /admin/api-keys
- Feature: Identity, RBAC & audit
- Auth: require tenant:admin
- Parameters: header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.admin.list_api_keys` -> `api.dependencies.require` -> `persistence.db.PostgresStore.__init__` -> `persistence.db._build_engine` -> `persistence.db._loop_id` -> `security.audit.AuditLogger.__init__` -> `security.policy.PolicyDecision.__init__` -> `security.policy.PolicyEngine.check` -> `security.policy.PolicyEngine.effective_permissions`
- Database: `api_keys` (read)
- External: none
- Response: HTTP 200, model `dict`

### POST /admin/api-keys
- Feature: Identity, RBAC & audit
- Auth: require tenant:admin
- Parameters: header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]; body(json):`user_id` string required; body(json):`name` string {'default': ''}; body(json):`scopes` array|null; body(json):`expires_in_days` integer|null
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.admin.issue_api_key` -> `api.dependencies.require` -> `persistence.db.PostgresStore.__init__` -> `persistence.db._build_engine` -> `persistence.db._loop_id` -> `security.api_key.generate_api_key` -> `security.api_key.hash_api_key` -> `security.audit.AuditLogger.__init__` -> `security.policy.PolicyDecision.__init__` -> `security.policy.PolicyEngine.check` -> `security.policy.PolicyEngine.effective_permissions` -> `security.provisioning.issue_api_key`
- Database: `api_keys` (insert/read), `users` (read)
- External: none
- Response: HTTP 201, model `dict`

### DELETE /admin/api-keys/{key_id}
- Feature: Identity, RBAC & audit
- Auth: require tenant:admin
- Parameters: path:`key_id` string required; header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.admin.revoke_api_key` -> `api.dependencies.require` -> `persistence.db.PostgresStore.__init__` -> `persistence.db._build_engine` -> `persistence.db._loop_id` -> `security.audit.AuditLogger.__init__` -> `security.policy.PolicyDecision.__init__` -> `security.policy.PolicyEngine.check` -> `security.policy.PolicyEngine.effective_permissions` -> `security.provisioning.revoke_api_key`
- Database: `api_keys` (read)
- External: none
- Response: HTTP 200, model `dict`

### GET /admin/audit
- Feature: Identity, RBAC & audit
- Auth: require audit:read
- Parameters: query:`limit` integer {'default': 100}; query:`action` [{'type': 'string'}, {'type': 'null'}]; query:`resource_id` [{'type': 'string'}, {'type': 'null'}]; header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.admin.read_audit_log` -> `api.dependencies.require` -> `persistence.db.PostgresStore.__init__` -> `persistence.db._build_engine` -> `persistence.db._loop_id` -> `security.audit.AuditLogger.__init__` -> `security.policy.PolicyDecision.__init__` -> `security.policy.PolicyEngine.check` -> `security.policy.PolicyEngine.effective_permissions`
- Database: `audit_log` (read)
- External: none
- Response: HTTP 200, model `dict`

### POST /admin/tenants
- Feature: Identity, RBAC & audit
- Auth: require tenant:admin
- Parameters: header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]; body(json):`slug` string required {'minLength': 1, 'maxLength': 128}; body(json):`name` string required {'minLength': 1, 'maxLength': 256}
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.admin.create_tenant` -> `api.dependencies.require` -> `persistence.db.PostgresStore.__init__` -> `persistence.db._build_engine` -> `persistence.db._loop_id` -> `security.audit.AuditLogger.__init__` -> `security.policy.PolicyDecision.__init__` -> `security.policy.PolicyEngine.check` -> `security.policy.PolicyEngine.effective_permissions` -> `security.provisioning.create_tenant`
- Database: `tenants` (insert/read)
- External: none
- Response: HTTP 201, model `dict`

### GET /admin/tenants/current
- Feature: Identity, RBAC & audit
- Auth: require tenant:admin
- Parameters: header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.admin.current_tenant` -> `api.dependencies.require` -> `persistence.db.PostgresStore.__init__` -> `persistence.db._build_engine` -> `persistence.db._loop_id` -> `security.audit.AuditLogger.__init__` -> `security.policy.PolicyDecision.__init__` -> `security.policy.PolicyEngine.check` -> `security.policy.PolicyEngine.effective_permissions`
- Database: `tenants` (read)
- External: none
- Response: HTTP 200, model `dict`

### GET /admin/users
- Feature: Identity, RBAC & audit
- Auth: require tenant:admin
- Parameters: header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.admin.list_users` -> `api.dependencies.require` -> `persistence.db.PostgresStore.__init__` -> `persistence.db._build_engine` -> `persistence.db._loop_id` -> `security.audit.AuditLogger.__init__` -> `security.policy.PolicyDecision.__init__` -> `security.policy.PolicyEngine.check` -> `security.policy.PolicyEngine.effective_permissions`
- Database: `users` (read)
- External: none
- Response: HTTP 200, model `dict`

### POST /admin/users
- Feature: Identity, RBAC & audit
- Auth: require tenant:admin
- Parameters: header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]; body(json):`email` string required {'minLength': 3, 'maxLength': 320}; body(json):`display_name` string {'default': ''}; body(json):`roles` array
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.admin.create_user` -> `api.dependencies.require` -> `persistence.db.PostgresStore.__init__` -> `persistence.db._build_engine` -> `persistence.db._loop_id` -> `security.audit.AuditLogger.__init__` -> `security.policy.PolicyDecision.__init__` -> `security.policy.PolicyEngine.check` -> `security.policy.PolicyEngine.effective_permissions` -> `security.provisioning.create_user`
- Database: `tenants` (read), `users` (insert/read)
- External: none
- Response: HTTP 201, model `dict`

### GET /agents
- Feature: Specialist agents
- Auth: require skill:read
- Parameters: header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.agents.list_agents` -> `agents.delegation.DelegationLimits.__init__` -> `agents.subagent.all_manifests` -> `agents.subagent.discover_agents` -> `api.dependencies.require` -> `persistence.db.PostgresStore.__init__` -> `persistence.db._build_engine` -> `persistence.db._loop_id` -> `security.audit.AuditLogger.__init__` -> `security.policy.PolicyDecision.__init__` -> `security.policy.PolicyEngine.check` -> `security.policy.PolicyEngine.effective_permissions`
- Database: none
- External: none
- Response: HTTP 200, model `dict`

### GET /agents/{name}
- Feature: Specialist agents
- Auth: require skill:read
- Parameters: path:`name` string required; header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.agents.get_agent_manifest` -> `agents.subagent.discover_agents` -> `agents.subagent.get_agent` -> `api.dependencies.require` -> `persistence.db.PostgresStore.__init__` -> `persistence.db._build_engine` -> `persistence.db._loop_id` -> `security.audit.AuditLogger.__init__` -> `security.policy.PolicyDecision.__init__` -> `security.policy.PolicyEngine.check` -> `security.policy.PolicyEngine.effective_permissions`
- Database: none
- External: none
- Response: HTTP 200, model `dict`

### GET /artifacts/{key:path}
- Feature: Ingestion & retrieval
- Auth: require attachment:read
- Parameters: path:`key` string required; header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.attachments.get_artifact` -> `api.dependencies.require` -> `persistence.blob_store.LocalBlobStore.__init__` -> `persistence.blob_store.is_key_in_tenant` -> `persistence.db.PostgresStore.__init__` -> `persistence.db._build_engine` -> `persistence.db._loop_id` -> `security.audit.AuditLogger.__init__` -> `security.policy.PolicyDecision.__init__` -> `security.policy.PolicyEngine.check` -> `security.policy.PolicyEngine.effective_permissions`
- Database: none
- External: blob store (local filesystem)
- Response: HTTP 200, JSON

### POST /attachments
- Feature: Ingestion & retrieval
- Auth: require attachment:upload
- Parameters: header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]; body(form-data):`file` string required
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.attachments.upload_attachment` -> `api.dependencies.require` -> `ingestion.pipeline._chunker_for` -> `ingestion.pipeline._set_status` -> `ingestion.pipeline.ingest` -> `persistence.blob_store.LocalBlobStore.__init__` -> `persistence.db.PostgresStore.__init__` -> `persistence.db._build_engine` -> `persistence.db._loop_id` -> `persistence.vector_store.PgVectorStore.__init__` -> `safety.untrusted.detect_injection_markers` -> `security.audit.AuditLogger.__init__` -> `security.policy.PolicyDecision.__init__`
  - ... and 2 more services: `security.policy.PolicyEngine.check`, `security.policy.PolicyEngine.effective_permissions`
- Database: `attachments` (insert/read)
- External: blob store (local filesystem), ingestion pipeline (parsers, OCR, embeddings)
- Response: HTTP 201, model `dict`

### MOUNT /code
- Feature: Engineering runtime (mounted)
- Sub-application: praxis.runtime HTTP API (sessions, messages, tools, files, IDE); gated by `code:execute`.

### GET /conversations
- Feature: Conversations
- Auth: require task:read
- Parameters: header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.conversations.list_conversations` -> `agents.conversation.ConversationService.__init__` -> `agents.conversation.ConversationService.list_for` -> `agents.critic.Critic.__init__` -> `agents.planner.Planner.__init__` -> `api.container._build_capability_factory` -> `api.container._completion_gate` -> `api.container.get_conversation_service` -> `api.container.get_orchestrator` -> `api.dependencies.require` -> `api.routes.conversations._serialize_conversation` -> `api.routes.conversations._service` -> `cache.memory_cache.InMemoryCache.__init__`
  - ... and 19 more services: `capabilities.synthesis.CapabilityFactory.__init__`, `capabilities.synthesis._approval_required_by_settings`, `llm.catalogue.LLMCatalogue.__init__`, `llm.catalogue._configured_overrides`, `llm.prompt_manager.PromptManager.__init__`, `orchestration.checkpoint.PraxisCheckpointSaver.__init__`, `orchestration.completion.CompletionGate.__init__`, `orchestration.orchestrator.Orchestrator.__init__`, `persistence.db.PostgresStore.__init__`, `persistence.db._build_engine`, `persistence.db._loop_id`, `persistence.graph_store.PgGraphStore.__init__`, `sandbox.executor.DockerSandboxExecutor.__init__`, `sandbox.executor.DockerSandboxExecutor._ensure_image`, `sandbox.executor.build_docker_client`, `security.audit.AuditLogger.__init__`, `security.policy.PolicyDecision.__init__`, `security.policy.PolicyEngine.check`, `security.policy.PolicyEngine.effective_permissions`
- Database: `conversations` (read)
- External: Docker sandbox, LLM provider (Anthropic/OpenAI), cache (memory/Redis)
- Response: HTTP 200, model `dict`

### POST /conversations
- Feature: Conversations
- Auth: require task:create
- Parameters: header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]; body(json):`title` string {'maxLength': 512, 'default': ''}; body(json):`connector_name` string|null
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.conversations.create_conversation` -> `agents.conversation.ConversationService.__init__` -> `agents.conversation.ConversationService.create` -> `agents.critic.Critic.__init__` -> `agents.planner.Planner.__init__` -> `api.container._build_capability_factory` -> `api.container._completion_gate` -> `api.container.get_conversation_service` -> `api.container.get_orchestrator` -> `api.dependencies.require` -> `api.routes.conversations._serialize_conversation` -> `api.routes.conversations._service` -> `cache.memory_cache.InMemoryCache.__init__`
  - ... and 19 more services: `capabilities.synthesis.CapabilityFactory.__init__`, `capabilities.synthesis._approval_required_by_settings`, `llm.catalogue.LLMCatalogue.__init__`, `llm.catalogue._configured_overrides`, `llm.prompt_manager.PromptManager.__init__`, `orchestration.checkpoint.PraxisCheckpointSaver.__init__`, `orchestration.completion.CompletionGate.__init__`, `orchestration.orchestrator.Orchestrator.__init__`, `persistence.db.PostgresStore.__init__`, `persistence.db._build_engine`, `persistence.db._loop_id`, `persistence.graph_store.PgGraphStore.__init__`, `sandbox.executor.DockerSandboxExecutor.__init__`, `sandbox.executor.DockerSandboxExecutor._ensure_image`, `sandbox.executor.build_docker_client`, `security.audit.AuditLogger.__init__`, `security.policy.PolicyDecision.__init__`, `security.policy.PolicyEngine.check`, `security.policy.PolicyEngine.effective_permissions`
- Database: `conversations` (insert/read)
- External: Docker sandbox, LLM provider (Anthropic/OpenAI), cache (memory/Redis)
- Response: HTTP 201, model `dict`

### GET /conversations/{conversation_id}/messages
- Feature: Conversations
- Auth: require task:read
- Parameters: path:`conversation_id` string required; header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.conversations.list_messages` -> `agents.conversation.ConversationService.__init__` -> `agents.conversation.ConversationService.get` -> `agents.conversation.ConversationService.messages` -> `agents.critic.Critic.__init__` -> `agents.planner.Planner.__init__` -> `api.container._build_capability_factory` -> `api.container._completion_gate` -> `api.container.get_conversation_service` -> `api.container.get_orchestrator` -> `api.dependencies.require` -> `api.routes.conversations._serialize_message` -> `api.routes.conversations._service`
  - ... and 20 more services: `cache.memory_cache.InMemoryCache.__init__`, `capabilities.synthesis.CapabilityFactory.__init__`, `capabilities.synthesis._approval_required_by_settings`, `llm.catalogue.LLMCatalogue.__init__`, `llm.catalogue._configured_overrides`, `llm.prompt_manager.PromptManager.__init__`, `orchestration.checkpoint.PraxisCheckpointSaver.__init__`, `orchestration.completion.CompletionGate.__init__`, `orchestration.orchestrator.Orchestrator.__init__`, `persistence.db.PostgresStore.__init__`, `persistence.db._build_engine`, `persistence.db._loop_id`, `persistence.graph_store.PgGraphStore.__init__`, `sandbox.executor.DockerSandboxExecutor.__init__`, `sandbox.executor.DockerSandboxExecutor._ensure_image`, `sandbox.executor.build_docker_client`, `security.audit.AuditLogger.__init__`, `security.policy.PolicyDecision.__init__`, `security.policy.PolicyEngine.check`, `security.policy.PolicyEngine.effective_permissions`
- Database: `conversations` (read), `messages` (read)
- External: Docker sandbox, LLM provider (Anthropic/OpenAI), cache (memory/Redis)
- Response: HTTP 200, model `dict`

### POST /conversations/{conversation_id}/messages
- Feature: Conversations
- Auth: require task:create
- Parameters: path:`conversation_id` string required; header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]; body(json):`text` string required {'minLength': 1}; body(json):`attachment_ids` array; body(json):`mode` ExecutionMode {'default': 'execute'}
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.conversations.send_message` -> `agents.answer.AssistantAnswer.__init__` -> `agents.answer.Evidence.__init__` -> `agents.answer._artifact_key_of` -> `agents.answer._render` -> `agents.answer._strip_fence` -> `agents.answer.build_evidence` -> `agents.answer.compose_answer` -> `agents.answer.deterministic_answer` -> `agents.conversation.ConversationService.__init__` -> `agents.conversation.ConversationService._answer_for` -> `agents.conversation.ConversationService._compose_intent` -> `agents.conversation.ConversationService._history_text`
  - ... and 35 more services: `agents.conversation.ConversationService._run_turn`, `agents.conversation.ConversationService._write_assistant_message`, `agents.conversation.ConversationService.get`, `agents.conversation.ConversationService.send`, `agents.conversation.TurnStarted.__init__`, `agents.conversation._truncate`, `agents.critic.Critic.__init__`, `agents.planner.Planner.__init__`, `api.container._build_capability_factory`, `api.container._completion_gate`, `api.container.get_conversation_service`, `api.container.get_orchestrator`, `api.dependencies.require`, `api.routes.conversations._service`, `cache.memory_cache.InMemoryCache.__init__`, `capabilities.synthesis.CapabilityFactory.__init__`, `capabilities.synthesis._approval_required_by_settings`, `core.execution_graph.PlanStep.__init__`, `llm.catalogue.LLMCatalogue.__init__`, `llm.catalogue._configured_overrides`, `llm.prompt_manager.PromptManager.__init__`, `orchestration.checkpoint.PraxisCheckpointSaver.__init__`, `orchestration.completion.CompletionGate.__init__`, `orchestration.orchestrator.Orchestrator.__init__`, `persistence.db.PostgresStore.__init__`, `persistence.db._build_engine`, `persistence.db._loop_id`, `persistence.graph_store.PgGraphStore.__init__`
- Database: `conversations` (read), `messages` (insert/read), `tasks` (read)
- External: Docker sandbox, LLM provider (Anthropic/OpenAI), cache (memory/Redis); dynamic dispatch: .complete() (resolved at run time)
- Response: HTTP 202, model `dict`

### GET /dashboards
- Feature: Analytics & dashboards
- Auth: require dashboard:read
- Parameters: header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.dashboards.list_dashboards` -> `api.dependencies.require` -> `persistence.db.PostgresStore.__init__` -> `persistence.db._build_engine` -> `persistence.db._loop_id` -> `security.audit.AuditLogger.__init__` -> `security.policy.PolicyDecision.__init__` -> `security.policy.PolicyEngine.check` -> `security.policy.PolicyEngine.effective_permissions`
- Database: `dashboards` (read)
- External: none
- Response: HTTP 200, model `dict`

### POST /dashboards
- Feature: Analytics & dashboards
- Auth: require dashboard:write
- Parameters: header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]; body(json):`spec` object required; body(json):`refresh_interval_seconds` integer|null
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.dashboards.create_dashboard` -> `analytics.dashboard.DashboardSpec.from_dict` -> `analytics.dashboard.DashboardSpec.to_dict` -> `analytics.dashboard.DashboardValidationError.__init__` -> `analytics.dashboard.FilterSpec.from_dict` -> `analytics.dashboard.PanelSpec.from_dict` -> `analytics.dashboard.QueryProvenance.from_dict` -> `analytics.dashboard.assert_valid_dashboard_spec` -> `analytics.dashboard.validate_dashboard_spec` -> `analytics.visualize.PlotlyVisualizer.required_roles` -> `analytics.visualize.PlotlyVisualizer.supported_chart_types` -> `api.dependencies.require` -> `api.routes.dashboards._validate`
  - ... and 7 more services: `persistence.db.PostgresStore.__init__`, `persistence.db._build_engine`, `persistence.db._loop_id`, `security.audit.AuditLogger.__init__`, `security.policy.PolicyDecision.__init__`, `security.policy.PolicyEngine.check`, `security.policy.PolicyEngine.effective_permissions`
- Database: `dashboards` (insert/read)
- External: analytics/visualisation (plotly, duckdb)
- Response: HTTP 201, model `dict`

### DELETE /dashboards/{dashboard_id}
- Feature: Analytics & dashboards
- Auth: require dashboard:write
- Parameters: path:`dashboard_id` string required; header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.dashboards.delete_dashboard` -> `api.dependencies.authorize_resource` -> `api.dependencies.authorize_resource_or_404` -> `api.dependencies.require` -> `persistence.db.PostgresStore.__init__` -> `persistence.db._build_engine` -> `persistence.db._loop_id` -> `security.audit.AuditLogger.__init__` -> `security.policy.PolicyDecision.__init__` -> `security.policy.PolicyEngine.check` -> `security.policy.PolicyEngine.effective_permissions`
- Database: `dashboards` (read)
- External: none
- Response: HTTP 200, model `dict`

### GET /dashboards/{dashboard_id}
- Feature: Analytics & dashboards
- Auth: require dashboard:read
- Parameters: path:`dashboard_id` string required; header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.dashboards.get_dashboard` -> `api.dependencies.authorize_resource` -> `api.dependencies.authorize_resource_or_404` -> `api.dependencies.require` -> `persistence.db.PostgresStore.__init__` -> `persistence.db._build_engine` -> `persistence.db._loop_id` -> `security.audit.AuditLogger.__init__` -> `security.policy.PolicyDecision.__init__` -> `security.policy.PolicyEngine.check` -> `security.policy.PolicyEngine.effective_permissions`
- Database: `dashboards` (read)
- External: none
- Response: HTTP 200, model `dict`

### PUT /dashboards/{dashboard_id}
- Feature: Analytics & dashboards
- Auth: require dashboard:write
- Parameters: path:`dashboard_id` string required; header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]; body(json):`spec` object required; body(json):`refresh_interval_seconds` integer|null
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.dashboards.update_dashboard` -> `analytics.dashboard.DashboardSpec.from_dict` -> `analytics.dashboard.DashboardSpec.to_dict` -> `analytics.dashboard.DashboardValidationError.__init__` -> `analytics.dashboard.FilterSpec.from_dict` -> `analytics.dashboard.PanelSpec.from_dict` -> `analytics.dashboard.QueryProvenance.from_dict` -> `analytics.dashboard.assert_valid_dashboard_spec` -> `analytics.dashboard.validate_dashboard_spec` -> `analytics.visualize.PlotlyVisualizer.required_roles` -> `analytics.visualize.PlotlyVisualizer.supported_chart_types` -> `api.dependencies.authorize_resource` -> `api.dependencies.authorize_resource_or_404`
  - ... and 9 more services: `api.dependencies.require`, `api.routes.dashboards._validate`, `persistence.db.PostgresStore.__init__`, `persistence.db._build_engine`, `persistence.db._loop_id`, `security.audit.AuditLogger.__init__`, `security.policy.PolicyDecision.__init__`, `security.policy.PolicyEngine.check`, `security.policy.PolicyEngine.effective_permissions`
- Database: `dashboards` (read)
- External: analytics/visualisation (plotly, duckdb)
- Response: HTTP 200, model `dict`

### POST /dashboards/{dashboard_id}/refresh
- Feature: Analytics & dashboards
- Auth: require dashboard:read
- Parameters: path:`dashboard_id` string required; query:`execute` boolean {'default': True}; header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.dashboards.refresh_dashboard` -> `analytics.dashboard.DashboardSpec.from_dict` -> `analytics.dashboard.DashboardSpec.to_dict` -> `analytics.dashboard.FilterSpec.from_dict` -> `analytics.dashboard.PanelSpec.from_dict` -> `analytics.dashboard.QueryProvenance.__init__` -> `analytics.dashboard.QueryProvenance.from_dict` -> `analytics.refresh.DashboardRefreshResult.__init__` -> `analytics.refresh.PanelRefreshResult.__init__` -> `analytics.refresh._normalize_rows` -> `analytics.refresh.refresh_dashboard` -> `analytics.refresh.refresh_panel` -> `api.dependencies.authorize_resource`
  - ... and 20 more services: `api.dependencies.authorize_resource_or_404`, `api.dependencies.require`, `connectors.bootstrap._discover_connector_modules`, `connectors.bootstrap._resilience_for`, `connectors.bootstrap.build_registry`, `connectors.factory.all_factories`, `connectors.mcp.mcp_connector.MCPConnector.__init__`, `connectors.registry.ConnectorRegistry.__init__`, `connectors.resilience.ConnectorResilience.__init__`, `connectors.resilience.RateLimit.__init__`, `connectors.resilience.ResilientConnector.__init__`, `persistence.db.PostgresStore.__init__`, `persistence.db._build_engine`, `persistence.db._loop_id`, `safety.sql_guard.QueryCostLimits.__init__`, `safety.sql_guard.SqlGuard.__init__`, `security.audit.AuditLogger.__init__`, `security.policy.PolicyDecision.__init__`, `security.policy.PolicyEngine.check`, `security.policy.PolicyEngine.effective_permissions`
- Database: `dashboards` (read)
- External: analytics/visualisation (plotly, duckdb), external connector (SQL/REST/GraphQL/Slack/GitHub/Prometheus/S3/Mongo/Neo4j/ES/MCP/web)
- Response: HTTP 200, model `dict`

### GET /health
- Feature: Health & observability
- Auth: none (public)
- Parameters: none
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.health.health` -> `api.container.run_health_checks` -> `core.interfaces.HealthStatus.__init__`
- Database: none
- External: none
- Response: HTTP 200, JSON

### POST /intent
- Feature: Task orchestration
- Auth: require task:create
- Parameters: header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]; body(json):`text` string required; body(json):`connector` string|null; body(json):`mode` ExecutionMode {'default': 'execute'}
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.tasks.create_intent` -> `agents.critic.Critic.__init__` -> `agents.planner.Planner.__init__` -> `api.container._build_capability_factory` -> `api.container._completion_gate` -> `api.container.get_orchestrator` -> `api.container.get_task_queue` -> `api.dependencies.require` -> `api.routes.tasks._submit` -> `cache.memory_cache.InMemoryCache.__init__` -> `capabilities.execution_mode.visible_skills` -> `capabilities.synthesis.CapabilityFactory.__init__` -> `capabilities.synthesis._approval_required_by_settings`
  - ... and 40 more services: `core.execution_graph.compute_levels`, `llm.catalogue.LLMCatalogue.__init__`, `llm.catalogue._configured_overrides`, `llm.prompt_manager.PromptManager.__init__`, `observability.logging.bind_correlation_id`, `orchestration.checkpoint.PraxisCheckpointSaver.__init__`, `orchestration.completion.CompletionGate.__init__`, `orchestration.episodes.EpisodicMemoryMixin._recall_episodes`, `orchestration.harness.Ledger.__init__`, `orchestration.orchestrator.Orchestrator.__init__`, `orchestration.orchestrator.Orchestrator._drive`, `orchestration.orchestrator.Orchestrator._drive_attempt`, `orchestration.orchestrator.Orchestrator._drive_with_ledger`, `orchestration.orchestrator.Orchestrator._fail_task`, `orchestration.orchestrator.Orchestrator._outcome`, `orchestration.orchestrator.Orchestrator._persist_ledger`, `orchestration.orchestrator.Orchestrator._publish_state`, `orchestration.orchestrator.Orchestrator._write_blocker`, `orchestration.orchestrator.Orchestrator.create_task`, `orchestration.orchestrator.Orchestrator.drive_task`, `orchestration.orchestrator.Orchestrator.start_task`, `orchestration.state.AttemptOutcome.__init__`, `orchestration.state.TaskContext.__init__`, `orchestration.state.describe_step`, `orchestration.state.extract_urls`, `orchestration.state.plan_to_json`, `orchestration.task_queue.TaskQueue.__init__`, `orchestration.task_queue.TaskQueue.enqueue`
- Database: `task_queue` (insert), `tasks` (insert/read)
- External: Docker sandbox, LLM provider (Anthropic/OpenAI), cache (memory/Redis)
- Response: HTTP 201, model `dict`

### POST /investigations
- Feature: Investigations (agentic loop)
- Auth: require task:create
- Parameters: header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]; body(json):`objective` string required {'minLength': 1}; body(json):`inputs` object; body(json):`max_iterations` integer {'minimum': 1.0, 'maximum': 20.0, 'default': 6}; body(json):`max_llm_calls` integer|null
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.investigations.investigate` -> `agents.contract.TaskContract.__init__` -> `agents.delegation.DelegationLimits.__init__` -> `agents.delegation.DelegationRegistry.__init__` -> `agents.investigator.AgentLoop.__init__` -> `agents.investigator.AgentLoop._build_graph` -> `agents.policy.ModelPolicy.__init__` -> `agents.subagent.all_agents` -> `agents.subagent.all_manifests` -> `agents.subagent.discover_agents` -> `api.dependencies.require` -> `api.routes.investigations._read_only_tools` -> `cache.memory_cache.InMemoryCache.__init__`
  - ... and 15 more services: `capabilities.registry.all_skills`, `llm.budget.Budget.__init__`, `llm.budget.BudgetTracker.__init__`, `llm.budget.Spend.__init__`, `llm.catalogue.LLMCatalogue.__init__`, `llm.catalogue._configured_overrides`, `llm.prompt_manager.PromptManager.__init__`, `persistence.db.PostgresStore.__init__`, `persistence.db._build_engine`, `persistence.db._loop_id`, `security.audit.AuditLogger.__init__`, `security.policy.PolicyDecision.__init__`, `security.policy.PolicyEngine.check`, `security.policy.PolicyEngine.effective_permissions`, `skills.discover_skills`
- Database: none
- External: LLM provider (Anthropic/OpenAI), cache (memory/Redis); dynamic dispatch: .run() (resolved at run time)
- Response: HTTP 200, model `dict`

### GET /livez
- Feature: Health & observability
- Auth: none (public)
- Parameters: none
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.health.livez`
- Database: none
- External: none
- Response: HTTP 200, model `dict`

### DELETE /memory
- Feature: Typed memory
- Auth: require task:create
- Parameters: query:`kind` string required; query:`key` string required; header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.memory.forget_memory` -> `api.dependencies.require` -> `api.routes.memory._scope` -> `memory.memory_types.MemoryScope.__init__` -> `memory.memory_types.MemoryStore.__init__` -> `persistence.db.PostgresStore.__init__` -> `persistence.db._build_engine` -> `persistence.db._loop_id` -> `security.audit.AuditLogger.__init__` -> `security.policy.PolicyDecision.__init__` -> `security.policy.PolicyEngine.check` -> `security.policy.PolicyEngine.effective_permissions`
- Database: none
- External: none
- Response: HTTP 200, model `dict`

### GET /memory
- Feature: Typed memory
- Auth: require task:read
- Parameters: query:`kind` [{'type': 'string'}, {'type': 'null'}]; query:`key` [{'type': 'string'}, {'type': 'null'}]; query:`limit` integer {'minimum': 1, 'maximum': 200, 'default': 50}; query:`trusted_only` boolean {'default': False}; header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.memory.recall_memories` -> `api.dependencies.require` -> `api.routes.memory._scope` -> `memory.memory_types.MemoryScope.__init__` -> `memory.memory_types.MemoryStore.__init__` -> `persistence.db.PostgresStore.__init__` -> `persistence.db._build_engine` -> `persistence.db._loop_id` -> `security.audit.AuditLogger.__init__` -> `security.policy.PolicyDecision.__init__` -> `security.policy.PolicyEngine.check` -> `security.policy.PolicyEngine.effective_permissions`
- Database: none
- External: none
- Response: HTTP 200, model `dict`

### GET /memory/history
- Feature: Typed memory
- Auth: require task:read
- Parameters: query:`kind` string required; query:`key` string required; header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.memory.memory_history` -> `api.dependencies.require` -> `api.routes.memory._scope` -> `memory.memory_types.MemoryScope.__init__` -> `memory.memory_types.MemoryStore.__init__` -> `persistence.db.PostgresStore.__init__` -> `persistence.db._build_engine` -> `persistence.db._loop_id` -> `security.audit.AuditLogger.__init__` -> `security.policy.PolicyDecision.__init__` -> `security.policy.PolicyEngine.check` -> `security.policy.PolicyEngine.effective_permissions`
- Database: none
- External: none
- Response: HTTP 200, model `dict`

### GET /metrics
- Feature: Health & observability
- Auth: none (public)
- Parameters: none
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.health.prometheus_metrics` -> `observability.metrics.MetricsRegistry.snapshot` -> `observability.prometheus._escape` -> `observability.prometheus._labels` -> `observability.prometheus._metric_name` -> `observability.prometheus._split_key` -> `observability.prometheus.render`
- Database: none
- External: none
- Response: HTTP 200, JSON

### GET /readyz
- Feature: Health & observability
- Auth: none (public)
- Parameters: none
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.health.health` -> `api.container.run_health_checks` -> `core.interfaces.HealthStatus.__init__`
- Database: none
- External: none
- Response: HTTP 200, JSON

### GET /schedules
- Feature: Scheduling
- Auth: require schedule:read
- Parameters: header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.schedules.list_schedules` -> `api.dependencies.require` -> `api.routes.schedules._serialize` -> `persistence.db.PostgresStore.__init__` -> `persistence.db._build_engine` -> `persistence.db._loop_id` -> `security.audit.AuditLogger.__init__` -> `security.policy.PolicyDecision.__init__` -> `security.policy.PolicyEngine.check` -> `security.policy.PolicyEngine.effective_permissions`
- Database: `schedules` (read)
- External: none
- Response: HTTP 200, model `dict`

### POST /schedules
- Feature: Scheduling
- Auth: require schedule:write
- Parameters: header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]; body(json):`name` string required {'minLength': 1, 'maxLength': 256}; body(json):`intent_text` string required {'minLength': 1}; body(json):`interval_seconds` integer|null; body(json):`cron` string|null; body(json):`timezone_name` string {'default': 'UTC'}; body(json):`overlap` OverlapPolicy {'default': 'skip'}; body(json):`missed_run` MissedRunPolicy {'default': 'run_once'}; body(json):`connector_name` string|null
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.schedules.create_schedule` -> `api.dependencies.require` -> `api.routes.schedules._serialize` -> `persistence.db.PostgresStore.__init__` -> `persistence.db._build_engine` -> `persistence.db._loop_id` -> `scheduling.schedules.Schedule.__init__` -> `scheduling.schedules.next_fire_time` -> `security.audit.AuditLogger.__init__` -> `security.policy.PolicyDecision.__init__` -> `security.policy.PolicyEngine.check` -> `security.policy.PolicyEngine.effective_permissions`
- Database: `schedules` (insert/read)
- External: none
- Response: HTTP 201, model `dict`

### DELETE /schedules/{schedule_id}
- Feature: Scheduling
- Auth: require schedule:write
- Parameters: path:`schedule_id` string required; header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.schedules.delete_schedule` -> `api.dependencies.authorize_resource` -> `api.dependencies.authorize_resource_or_404` -> `api.dependencies.require` -> `persistence.db.PostgresStore.__init__` -> `persistence.db._build_engine` -> `persistence.db._loop_id` -> `security.audit.AuditLogger.__init__` -> `security.policy.PolicyDecision.__init__` -> `security.policy.PolicyEngine.check` -> `security.policy.PolicyEngine.effective_permissions`
- Database: `schedules` (read)
- External: none
- Response: HTTP 200, model `dict`

### GET /schedules/{schedule_id}
- Feature: Scheduling
- Auth: require schedule:read
- Parameters: path:`schedule_id` string required; header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.schedules.get_schedule` -> `api.dependencies.authorize_resource` -> `api.dependencies.authorize_resource_or_404` -> `api.dependencies.require` -> `api.routes.schedules._serialize` -> `persistence.db.PostgresStore.__init__` -> `persistence.db._build_engine` -> `persistence.db._loop_id` -> `security.audit.AuditLogger.__init__` -> `security.policy.PolicyDecision.__init__` -> `security.policy.PolicyEngine.check` -> `security.policy.PolicyEngine.effective_permissions`
- Database: `schedule_runs` (read), `schedules` (read)
- External: none
- Response: HTTP 200, model `dict`

### PATCH /schedules/{schedule_id}
- Feature: Scheduling
- Auth: require schedule:write
- Parameters: path:`schedule_id` string required; header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]; body(json):`name` string|null; body(json):`intent_text` string|null; body(json):`interval_seconds` integer|null; body(json):`cron` string|null; body(json):`timezone_name` string|null; body(json):`state` ScheduleState|null; body(json):`overlap` OverlapPolicy|null; body(json):`missed_run` MissedRunPolicy|null
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.schedules.update_schedule` -> `api.dependencies.authorize_resource` -> `api.dependencies.authorize_resource_or_404` -> `api.dependencies.require` -> `api.routes.schedules._serialize` -> `api.routes.schedules._to_schedule` -> `persistence.db.PostgresStore.__init__` -> `persistence.db._build_engine` -> `persistence.db._loop_id` -> `scheduling.schedules.Schedule.__init__` -> `scheduling.schedules.next_fire_time` -> `security.audit.AuditLogger.__init__` -> `security.policy.PolicyDecision.__init__`
  - ... and 2 more services: `security.policy.PolicyEngine.check`, `security.policy.PolicyEngine.effective_permissions`
- Database: `schedules` (read)
- External: none
- Response: HTTP 200, model `dict`

### POST /semantic/describe
- Feature: Semantic layer
- Auth: require task:read
- Parameters: header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]; body(json):`layer` object required
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.semantic.describe_layer` -> `api.dependencies.require` -> `api.routes.semantic._build` -> `persistence.db.PostgresStore.__init__` -> `persistence.db._build_engine` -> `persistence.db._loop_id` -> `security.audit.AuditLogger.__init__` -> `security.policy.PolicyDecision.__init__` -> `security.policy.PolicyEngine.check` -> `security.policy.PolicyEngine.effective_permissions` -> `semantic.loader._grain` -> `semantic.loader._metric_type` -> `semantic.loader.dimension_from_dict`
  - ... and 11 more services: `semantic.loader.join_from_dict`, `semantic.loader.layer_from_dict`, `semantic.loader.layer_to_dict`, `semantic.loader.metric_from_dict`, `semantic.model.Dimension.__init__`, `semantic.model.Entity.__init__`, `semantic.model.GlossaryTerm.__init__`, `semantic.model.Grain.__init__`, `semantic.model.Join.__init__`, `semantic.model.Metric.__init__`, `semantic.model.SemanticLayer.__init__`
- Database: none
- External: none
- Response: HTTP 200, model `dict`

### POST /semantic/validate
- Feature: Semantic layer
- Auth: require task:read
- Parameters: header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]; body(json):`layer` object required; body(json):`metrics` array; body(json):`dimensions` array
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.semantic.validate` -> `api.dependencies.require` -> `api.routes.semantic._build` -> `persistence.db.PostgresStore.__init__` -> `persistence.db._build_engine` -> `persistence.db._loop_id` -> `security.audit.AuditLogger.__init__` -> `security.policy.PolicyDecision.__init__` -> `security.policy.PolicyEngine.check` -> `security.policy.PolicyEngine.effective_permissions` -> `semantic.loader._grain` -> `semantic.loader._metric_type` -> `semantic.loader.dimension_from_dict`
  - ... and 19 more services: `semantic.loader.join_from_dict`, `semantic.loader.layer_from_dict`, `semantic.loader.metric_from_dict`, `semantic.model.Dimension.__init__`, `semantic.model.Entity.__init__`, `semantic.model.GlossaryTerm.__init__`, `semantic.model.Grain.__init__`, `semantic.model.Join.__init__`, `semantic.model.Metric.__init__`, `semantic.model.SemanticLayer.__init__`, `semantic.validation.MetricValidationError.__init__`, `semantic.validation.ValidationIssue.__init__`, `semantic.validation._check_fan_out`, `semantic.validation._check_freshness`, `semantic.validation._check_grain`, `semantic.validation._check_multi_metric_compatibility`, `semantic.validation._check_non_additive`, `semantic.validation._grains_compatible`, `semantic.validation.validate_query_request`
- Database: none
- External: none
- Response: HTTP 200, model `dict`

### GET /skills
- Feature: Capabilities (skills)
- Auth: require skill:read
- Parameters: header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.skills.list_skills` -> `api.dependencies.require` -> `api.routes.skills._serialize` -> `capabilities.procedure_registry.describe_loaded` -> `capabilities.registry.all_skills` -> `persistence.db.PostgresStore.__init__` -> `persistence.db._build_engine` -> `persistence.db._loop_id` -> `security.audit.AuditLogger.__init__` -> `security.policy.PolicyDecision.__init__` -> `security.policy.PolicyEngine.check` -> `security.policy.PolicyEngine.effective_permissions`
- Database: `skills` (read)
- External: none
- Response: HTTP 200, model `dict`

### POST /skills
- Feature: Capabilities (skills)
- Auth: require skill:synthesize
- Parameters: header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]; body(json):`markdown` string required {'minLength': 1}
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.skills.create_skill` -> `api.dependencies.require` -> `api.routes.skills._serialize` -> `capabilities.manifest.SkillManifest.from_markdown` -> `capabilities.manifest._parse_frontmatter` -> `capabilities.manifest.compute_code_hash` -> `capabilities.procedure.ProcedureError.__init__` -> `capabilities.procedure.ProcedureSkill.__init__` -> `capabilities.procedure.ProcedureSkill._build_chain` -> `capabilities.procedure.SkillLookup.__init__` -> `capabilities.procedure._StepSpec.__init__` -> `capabilities.procedure._derive_risk` -> `capabilities.procedure_registry._lookup`
  - ... and 14 more services: `capabilities.procedure_registry.compile_markdown`, `capabilities.procedure_registry.register_procedure`, `capabilities.registry.register_skill`, `capabilities.toollink.ToolChain.__init__`, `capabilities.toollink.ToolChain.validate`, `capabilities.toollink.ToolLink.__init__`, `capabilities.toollink.ToolLinkError.__init__`, `persistence.db.PostgresStore.__init__`, `persistence.db._build_engine`, `persistence.db._loop_id`, `security.audit.AuditLogger.__init__`, `security.policy.PolicyDecision.__init__`, `security.policy.PolicyEngine.check`, `security.policy.PolicyEngine.effective_permissions`
- Database: `skills` (insert/read)
- External: none
- Response: HTTP 201, model `dict`

### POST /skills/{name}/approve
- Feature: Capabilities (skills)
- Auth: require skill:approve
- Parameters: path:`name` string required; header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]; body(json):`version` integer {'minimum': 1.0, 'default': 1}; body(json):`expected_code_hash` string|null
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.skills.approve_skill` -> `api.dependencies.require` -> `api.routes.skills._serialize` -> `capabilities.manifest.SkillManifest.from_markdown` -> `capabilities.manifest._parse_frontmatter` -> `capabilities.procedure.ProcedureError.__init__` -> `capabilities.procedure.ProcedureSkill.__init__` -> `capabilities.procedure.ProcedureSkill._build_chain` -> `capabilities.procedure.SkillLookup.__init__` -> `capabilities.procedure._StepSpec.__init__` -> `capabilities.procedure._derive_risk` -> `capabilities.procedure_registry._lookup` -> `capabilities.procedure_registry.activate_procedure`
  - ... and 14 more services: `capabilities.procedure_registry.compile_markdown`, `capabilities.publication.SkillPublisher.__init__`, `capabilities.registry.register_skill`, `capabilities.toollink.ToolChain.__init__`, `capabilities.toollink.ToolChain.validate`, `capabilities.toollink.ToolLink.__init__`, `capabilities.toollink.ToolLinkError.__init__`, `persistence.db.PostgresStore.__init__`, `persistence.db._build_engine`, `persistence.db._loop_id`, `security.audit.AuditLogger.__init__`, `security.policy.PolicyDecision.__init__`, `security.policy.PolicyEngine.check`, `security.policy.PolicyEngine.effective_permissions`
- Database: `skills` (read)
- External: none
- Response: HTTP 200, model `dict`

### GET /tasks/{task_id}
- Feature: Task orchestration
- Auth: require task:read
- Parameters: path:`task_id` string required; header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.tasks.get_task` -> `api.dependencies.authorize_resource` -> `api.dependencies.authorize_resource_or_404` -> `api.dependencies.require` -> `persistence.db.PostgresStore.__init__` -> `persistence.db._build_engine` -> `persistence.db._loop_id` -> `security.audit.AuditLogger.__init__` -> `security.policy.PolicyDecision.__init__` -> `security.policy.PolicyEngine.check` -> `security.policy.PolicyEngine.effective_permissions`
- Database: `tasks` (read)
- External: none
- Response: HTTP 200, model `dict`

### POST /tasks/{task_id}/approve
- Feature: Task orchestration
- Auth: require task:approve
- Parameters: path:`task_id` string required; header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]; body(json):`approved` boolean required
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.tasks.approve_task` -> `agents.critic.Critic.__init__` -> `agents.planner.Planner.__init__` -> `api.container._build_capability_factory` -> `api.container._completion_gate` -> `api.container.get_orchestrator` -> `api.dependencies.authorize_resource` -> `api.dependencies.authorize_resource_or_404` -> `api.dependencies.require` -> `cache.memory_cache.InMemoryCache.__init__` -> `capabilities.synthesis.CapabilityFactory.__init__` -> `capabilities.synthesis._approval_required_by_settings` -> `core.execution_graph.PlanStep.__init__`
  - ... and 33 more services: `llm.catalogue.LLMCatalogue.__init__`, `llm.catalogue._configured_overrides`, `llm.prompt_manager.PromptManager.__init__`, `orchestration.approvals.ApprovalMixin._paused_index`, `orchestration.approvals.ApprovalMixin._rebuild_context`, `orchestration.approvals.ApprovalMixin._resume_payload`, `orchestration.approvals.ApprovalMixin.resume_after_approval`, `orchestration.checkpoint.PraxisCheckpointSaver.__init__`, `orchestration.completion.CompletionGate.__init__`, `orchestration.graph_engine._make_node`, `orchestration.graph_engine._node_name`, `orchestration.graph_engine._terminal_indices`, `orchestration.graph_engine.build_task_graph`, `orchestration.orchestrator.Orchestrator.__init__`, `orchestration.state.TaskContext.__init__`, `orchestration.state.plan_from_json`, `persistence.db.PostgresStore.__init__`, `persistence.db._build_engine`, `persistence.db._loop_id`, `persistence.graph_store.PgGraphStore.__init__`, `sandbox.executor.DockerSandboxExecutor.__init__`, `sandbox.executor.DockerSandboxExecutor._ensure_image`, `sandbox.executor.build_docker_client`, `security.approval.ApprovalExpiredError.__init__`, `security.approval.decide_approval`, `security.audit.AuditLogger.__init__`, `security.policy.PermissionDeniedError.__init__`, `security.policy.PolicyDecision.__init__`
- Database: `approval_records` (read), `tasks` (read)
- External: Docker sandbox, LLM provider (Anthropic/OpenAI), cache (memory/Redis)
- Response: HTTP 200, model `dict`

### POST /tasks/{task_id}/cancel
- Feature: Task orchestration
- Auth: require task:cancel
- Parameters: path:`task_id` string required; header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.tasks.cancel_task` -> `agents.critic.Critic.__init__` -> `agents.planner.Planner.__init__` -> `api.container._build_capability_factory` -> `api.container._completion_gate` -> `api.container.get_orchestrator` -> `api.dependencies.authorize_resource` -> `api.dependencies.authorize_resource_or_404` -> `api.dependencies.require` -> `cache.memory_cache.InMemoryCache.__init__` -> `capabilities.synthesis.CapabilityFactory.__init__` -> `capabilities.synthesis._approval_required_by_settings` -> `core.events.task_state_snapshot`
  - ... and 22 more services: `llm.catalogue.LLMCatalogue.__init__`, `llm.catalogue._configured_overrides`, `llm.prompt_manager.PromptManager.__init__`, `observability.logging.bind_correlation_id`, `orchestration.checkpoint.PraxisCheckpointSaver.__init__`, `orchestration.completion.CompletionGate.__init__`, `orchestration.orchestrator.Orchestrator.__init__`, `orchestration.orchestrator.Orchestrator._publish_state`, `orchestration.orchestrator.Orchestrator._release_thread`, `orchestration.orchestrator.Orchestrator.cancel_task`, `persistence.db.PostgresStore.__init__`, `persistence.db._build_engine`, `persistence.db._loop_id`, `persistence.graph_store.PgGraphStore.__init__`, `sandbox.executor.DockerSandboxExecutor.__init__`, `sandbox.executor.DockerSandboxExecutor._ensure_image`, `sandbox.executor.build_docker_client`, `security.audit.AuditLogger.__init__`, `security.policy.PolicyDecision.__init__`, `security.policy.PolicyEngine.check`, `security.policy.PolicyEngine.effective_permissions`, `skills.delegate.release_delegation_state`
- Database: `tasks` (read)
- External: Docker sandbox, LLM provider (Anthropic/OpenAI), cache (memory/Redis)
- Response: HTTP 200, model `dict`

### POST /tasks/{task_id}/clarify
- Feature: Task orchestration
- Auth: require task:approve
- Parameters: path:`task_id` string required; header:`X-API-Key` [{'type': 'string'}, {'type': 'null'}]; header:`authorization` [{'type': 'string'}, {'type': 'null'}]; body(json):`answer` string required
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.tasks.clarify_task` -> `api.dependencies.authorize_resource` -> `api.dependencies.authorize_resource_or_404` -> `api.dependencies.require` -> `persistence.db.PostgresStore.__init__` -> `persistence.db._build_engine` -> `persistence.db._loop_id` -> `security.audit.AuditLogger.__init__` -> `security.policy.PolicyDecision.__init__` -> `security.policy.PolicyEngine.check` -> `security.policy.PolicyEngine.effective_permissions`
- Database: `tasks` (read)
- External: none
- Response: HTTP 200, model `dict`

### WS /tasks/{task_id}/stream
- Feature: Task orchestration
- Auth: none (public)
- Parameters: websocket: task_id path, server-pushed events
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.tasks.stream_task` -> `api.routes.tasks._wait_for_client_disconnect` -> `core.events.TaskEventBus.subscribe` -> `core.events.TaskEventBus.unsubscribe` -> `core.events.task_state_snapshot` -> `persistence.db.PostgresStore.__init__` -> `persistence.db._build_engine` -> `persistence.db._loop_id` -> `security.api_key.hash_api_key` -> `security.api_key.looks_like_api_key` -> `security.authentication.AuthenticationError.__init__` -> `security.authentication.authenticate_api_key` -> `security.authentication.extract_credential`
  - ... and 1 more services: `security.principal.Principal.__init__`
- Database: `api_keys` (read), `tasks` (read), `tenants` (read), `users` (read)
- External: none
- Response: WebSocket messages (task state snapshots)

### POST /webhook/alert
- Feature: Alert-driven tasks
- Auth: none (public)
- Parameters: none
- Chain: request -> middleware -> auth -> validation -> `praxis.api.routes.tasks.webhook_alert` -> `agents.critic.Critic.__init__` -> `agents.planner.Planner.__init__` -> `api.container._build_capability_factory` -> `api.container._completion_gate` -> `api.container.get_orchestrator` -> `api.container.get_task_queue` -> `api.routes.tasks._submit` -> `cache.memory_cache.InMemoryCache.__init__` -> `capabilities.execution_mode.visible_skills` -> `capabilities.synthesis.CapabilityFactory.__init__` -> `capabilities.synthesis._approval_required_by_settings` -> `core.execution_graph.compute_levels`
  - ... and 36 more services: `llm.catalogue.LLMCatalogue.__init__`, `llm.catalogue._configured_overrides`, `llm.prompt_manager.PromptManager.__init__`, `observability.logging.bind_correlation_id`, `orchestration.checkpoint.PraxisCheckpointSaver.__init__`, `orchestration.completion.CompletionGate.__init__`, `orchestration.episodes.EpisodicMemoryMixin._recall_episodes`, `orchestration.harness.Ledger.__init__`, `orchestration.orchestrator.Orchestrator.__init__`, `orchestration.orchestrator.Orchestrator._drive`, `orchestration.orchestrator.Orchestrator._drive_attempt`, `orchestration.orchestrator.Orchestrator._drive_with_ledger`, `orchestration.orchestrator.Orchestrator._fail_task`, `orchestration.orchestrator.Orchestrator._outcome`, `orchestration.orchestrator.Orchestrator._persist_ledger`, `orchestration.orchestrator.Orchestrator._publish_state`, `orchestration.orchestrator.Orchestrator._write_blocker`, `orchestration.orchestrator.Orchestrator.create_task`, `orchestration.orchestrator.Orchestrator.drive_task`, `orchestration.orchestrator.Orchestrator.start_task`, `orchestration.state.AttemptOutcome.__init__`, `orchestration.state.TaskContext.__init__`, `orchestration.state.describe_step`, `orchestration.state.extract_urls`, `orchestration.state.plan_to_json`, `orchestration.task_queue.TaskQueue.__init__`, `orchestration.task_queue.TaskQueue.enqueue`, `orchestration.task_queue.principal_to_json`
- Database: `task_queue` (insert), `tasks` (insert/read)
- External: Docker sandbox, LLM provider (Anthropic/OpenAI), cache (memory/Redis)
- Response: HTTP 201, model `dict`

## Background jobs (reverse trace)

- `record_health_scan` (scheduler job): database `health_history` (insert/read/write); external none
- `sweep_stale_approvals` (scheduler job): database `tasks` (read); external none
- `run_due_schedules` (scheduler job): database `schedule_runs` (insert/read), `schedules` (read), `tasks` (insert/read); external Docker sandbox, LLM provider (Anthropic/OpenAI), cache (memory/Redis)

## Table -> callers

- `api_keys`: DELETE /admin/api-keys/{key_id}, GET /admin/api-keys, POST /admin/api-keys, WS /tasks/{task_id}/stream
- `approval_records`: POST /tasks/{task_id}/approve
- `attachments`: POST /attachments
- `audit_log`: GET /admin/audit
- `conversations`: GET /conversations, GET /conversations/{conversation_id}/messages, POST /conversations, POST /conversations/{conversation_id}/messages
- `dashboards`: DELETE /dashboards/{dashboard_id}, GET /dashboards, GET /dashboards/{dashboard_id}, POST /dashboards, POST /dashboards/{dashboard_id}/refresh, PUT /dashboards/{dashboard_id}
- `dead_letter`: not resolved statically: reached through objects held at run time (checkpointer, vector/graph store, memory store, dead-letter queue); see reports/execution-report.md for the observed writes
- `graph_edges`: not resolved statically: reached through objects held at run time (checkpointer, vector/graph store, memory store, dead-letter queue); see reports/execution-report.md for the observed writes
- `health_history`: job record_health_scan
- `langgraph_checkpoints`: not resolved statically: reached through objects held at run time (checkpointer, vector/graph store, memory store, dead-letter queue); see reports/execution-report.md for the observed writes
- `langgraph_writes`: not resolved statically: reached through objects held at run time (checkpointer, vector/graph store, memory store, dead-letter queue); see reports/execution-report.md for the observed writes
- `memory_entries`: not resolved statically: reached through objects held at run time (checkpointer, vector/graph store, memory store, dead-letter queue); see reports/execution-report.md for the observed writes
- `messages`: GET /conversations/{conversation_id}/messages, POST /conversations/{conversation_id}/messages
- `schedule_runs`: GET /schedules/{schedule_id}, job run_due_schedules
- `schedules`: DELETE /schedules/{schedule_id}, GET /schedules, GET /schedules/{schedule_id}, PATCH /schedules/{schedule_id}, POST /schedules, job run_due_schedules
- `skills`: GET /skills, POST /skills, POST /skills/{name}/approve
- `task_queue`: POST /intent, POST /webhook/alert
- `tasks`: GET /tasks/{task_id}, POST /conversations/{conversation_id}/messages, POST /intent, POST /tasks/{task_id}/approve, POST /tasks/{task_id}/cancel, POST /tasks/{task_id}/clarify, POST /webhook/alert, WS /tasks/{task_id}/stream, job run_due_schedules, job sweep_stale_approvals
- `tenants`: GET /admin/tenants/current, POST /admin/tenants, POST /admin/users, WS /tasks/{task_id}/stream
- `users`: GET /admin/users, POST /admin/api-keys, POST /admin/users, WS /tasks/{task_id}/stream
- `vector_chunks`: not resolved statically: reached through objects held at run time (checkpointer, vector/graph store, memory store, dead-letter queue); see reports/execution-report.md for the observed writes

## Feature -> API

- **Alert-driven tasks**: POST /webhook/alert
- **Analytics & dashboards**: DELETE /dashboards/{dashboard_id}, GET /dashboards, GET /dashboards/{dashboard_id}, POST /dashboards, POST /dashboards/{dashboard_id}/refresh, PUT /dashboards/{dashboard_id}
- **Capabilities (skills)**: GET /skills, POST /skills, POST /skills/{name}/approve
- **Conversations**: GET /conversations, GET /conversations/{conversation_id}/messages, POST /conversations, POST /conversations/{conversation_id}/messages
- **Engineering runtime (mounted)**: MOUNT /code
- **Health & observability**: GET /health, GET /livez, GET /metrics, GET /readyz
- **Identity, RBAC & audit**: DELETE /admin/api-keys/{key_id}, GET /admin/api-keys, GET /admin/audit, GET /admin/tenants/current, GET /admin/users, POST /admin/api-keys, POST /admin/tenants, POST /admin/users
- **Ingestion & retrieval**: GET /artifacts/{key:path}, POST /attachments
- **Investigations (agentic loop)**: POST /investigations
- **Scheduling**: DELETE /schedules/{schedule_id}, GET /schedules, GET /schedules/{schedule_id}, PATCH /schedules/{schedule_id}, POST /schedules
- **Semantic layer**: POST /semantic/describe, POST /semantic/validate
- **Specialist agents**: GET /agents, GET /agents/{name}
- **Task orchestration**: GET /tasks/{task_id}, POST /intent, POST /tasks/{task_id}/approve, POST /tasks/{task_id}/cancel, POST /tasks/{task_id}/clarify, WS /tasks/{task_id}/stream
- **Typed memory**: DELETE /memory, GET /memory, GET /memory/history

## Most-used services (service -> number of APIs that reach it)

- `persistence.db.PostgresStore.__init__`: 43 APIs
- `persistence.db._build_engine`: 43 APIs
- `persistence.db._loop_id`: 43 APIs
- `security.audit.AuditLogger.__init__`: 42 APIs
- `api.dependencies.require`: 41 APIs
- `security.policy.PolicyDecision.__init__`: 41 APIs
- `security.policy.PolicyEngine.check`: 41 APIs
- `security.policy.PolicyEngine.effective_permissions`: 41 APIs
- `api.dependencies.authorize_resource`: 11 APIs
- `api.dependencies.authorize_resource_or_404`: 11 APIs
- `cache.memory_cache.InMemoryCache.__init__`: 9 APIs
- `llm.catalogue.LLMCatalogue.__init__`: 9 APIs
- `llm.catalogue._configured_overrides`: 9 APIs
- `llm.prompt_manager.PromptManager.__init__`: 9 APIs
- `agents.critic.Critic.__init__`: 8 APIs
- `agents.planner.Planner.__init__`: 8 APIs
- `api.container._build_capability_factory`: 8 APIs
- `api.container._completion_gate`: 8 APIs
- `api.container.get_orchestrator`: 8 APIs
- `capabilities.synthesis.CapabilityFactory.__init__`: 8 APIs
- `capabilities.synthesis._approval_required_by_settings`: 8 APIs
- `orchestration.checkpoint.PraxisCheckpointSaver.__init__`: 8 APIs
- `orchestration.completion.CompletionGate.__init__`: 8 APIs
- `orchestration.orchestrator.Orchestrator.__init__`: 8 APIs
- `persistence.graph_store.PgGraphStore.__init__`: 8 APIs
