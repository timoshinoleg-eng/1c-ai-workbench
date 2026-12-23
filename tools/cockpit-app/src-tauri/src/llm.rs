//! OpenAI-compatible chat client used by the Cockpit chat tab.
//!
//! Minimal, blocking-friendly HTTP wrapper around the `/chat/completions`
//! endpoint. Tool calling is implemented as a synchronous loop: the model
//! can ask to call a tool, the cockpit invokes the tool against the running
//! MCP servers, the result is fed back to the model, and the loop continues
//! until the model returns a plain text answer.
//!
//! The wrapper is intentionally small. Streaming is not supported in v0.2.0
//! because the UI is a simple input/output panel; clients receive the whole
//! final answer at once.

use std::collections::HashSet;
use std::time::Duration;

use serde::{
    de::{MapAccess, Visitor},
    Deserialize, Deserializer, Serialize,
};
use serde_json::{json, Value};

use crate::config::LlmConfig;
use crate::mcp::{McpManager, ServerStatus};

/// A single chat message that goes into the request `messages` array.
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ChatMessage {
    pub role: String,
    pub content: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub tool_call_id: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub name: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub tool_calls: Option<Value>,
}

/// One entry in the chat response history returned to the UI.
/// A turn can be either a final text answer or a tool call record.
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ChatTurn {
    pub role: String,
    pub content: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub tool_name: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub tool_result: Option<String>,
}

/// The full result of a single chat request from the UI's perspective.
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ChatResponse {
    pub final_text: String,
    pub turns: Vec<ChatTurn>,
    pub model: String,
}

/// The role played in the system prompt. Russian/English. The actual text
/// gets translated at the i18n layer; this module just sends a string.
pub const SYSTEM_PROMPT_RU: &str = "\
Ты — локальный AI-ассистент для работы с выгрузкой конфигурации 1С:Предприятие. \
Отвечай простыми словами. Называй конкретные файлы, объекты метаданных и \
строки кода, которые нашёл через инструменты. Если готового ответа нет — \
честно скажи. После ответа укажи, как пользователь может проверить ответ \
руками. Не выдумывай факты, которых нет в выгрузке. \
\
Используй инструменты (1c-code-index, 1c-skills, 1c-prompt-gallery, \
1c-help-index) для поиска файлов, символов, справки и метаданных.";

const REQUEST_TIMEOUT: Duration = Duration::from_secs(120);
const MAX_TOOL_ROUNDS: usize = 5;

#[derive(Serialize)]
struct OpenAiRequest<'a> {
    model: &'a str,
    messages: Vec<Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    tools: Option<Vec<Value>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    tool_choice: Option<&'static str>,
    temperature: f32,
    #[serde(skip_serializing_if = "Option::is_none")]
    thinking: Option<Value>,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum ChatDialect {
    OpenAi,
    DeepSeek,
    Gemini,
}

impl ChatDialect {
    fn for_approved_url(url: &str) -> Result<Self, String> {
        match url {
            "https://api.openai.com/v1/chat/completions" => Ok(Self::OpenAi),
            "https://api.deepseek.com/chat/completions"
            | "https://api.deepseek.com/v1/chat/completions" => Ok(Self::DeepSeek),
            "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions" => {
                Ok(Self::Gemini)
            }
            _ => Err("External chat protocol is not supported.".into()),
        }
    }
}

fn build_chat_request<'a>(
    dialect: ChatDialect,
    model: &'a str,
    messages: &[Value],
    tools: &[Value],
) -> OpenAiRequest<'a> {
    OpenAiRequest {
        model,
        messages: messages.to_vec(),
        tools: if tools.is_empty() {
            None
        } else {
            Some(tools.to_vec())
        },
        tool_choice: if tools.is_empty() { None } else { Some("auto") },
        temperature: 0.2,
        // DeepSeek requires reasoning_content to be replayed for tool
        // continuations in thinking mode. This first contract supports only
        // explicit non-thinking mode; it does not persist reasoning.
        thinking: (dialect == ChatDialect::DeepSeek).then(|| json!({"type":"disabled"})),
    }
}

#[derive(Deserialize)]
struct OpenAiResponse {
    #[serde(default)]
    choices: Vec<OpenAiChoice>,
    #[serde(default)]
    model: Option<String>,
}

impl std::fmt::Debug for OpenAiResponse {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("OpenAiResponse").finish_non_exhaustive()
    }
}

#[derive(Deserialize)]
struct OpenAiChoice {
    message: OpenAiAssistantMessage,
    finish_reason: String,
}

#[derive(Deserialize)]
struct OpenAiAssistantMessage {
    role: String,
    #[serde(default)]
    content: Option<String>,
    #[serde(default)]
    tool_calls: Option<Vec<OpenAiToolCall>>,
    #[serde(default)]
    reasoning_content: Option<String>,
    #[serde(default)]
    extra_content: Option<GeminiExtra>,
    // GigaChat v1 is a different protocol. Reject native continuation fields
    // instead of interpreting them as a successful text-only completion.
    #[serde(default)]
    function_call: Option<Value>,
    #[serde(default)]
    functions_state_id: Option<Value>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct OpenAiToolCall {
    id: String,
    #[serde(rename = "type")]
    kind: String,
    #[serde(default)]
    function: Option<OpenAiFunction>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    extra_content: Option<GeminiExtra>,
}

// Deliberately typed and narrow: never forward arbitrary response fields.
// Preserve signatures byte-for-byte as opaque strings at their wire location.
#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct GeminiExtra {
    google: GeminiGoogleExtra,
}

#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct GeminiGoogleExtra {
    thought_signature: String,
}

impl std::fmt::Debug for GeminiExtra {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("GeminiExtra").finish_non_exhaustive()
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct OpenAiFunction {
    name: String,
    #[serde(default)]
    arguments: Option<String>,
}

/// Fail closed before reading a key, starting MCP servers or doing HTTP.
/// The current application has no backend-verified synthetic scope: a path,
/// a UI toggle, an environment variable or possession of a key is not
/// evidence that a dump and model history are safe to transfer. Keep this
/// guard closed until a separate trusted authorization binds the exact
/// synthetic inputs, running read-only server identities and endpoint.
pub fn require_external_chat_scope() -> Result<(), String> {
    Err("External chat is disabled: approved synthetic scope is not available.".into())
}

pub fn build_system_prompt(_dump_path: &str) -> String {
    SYSTEM_PROMPT_RU.to_string()
}

/// Compare exact currently supported origins and paths, not a hostname
/// suffix, URL prefix or caller-controlled URL component. GigaChat needs
/// its own OAuth protocol and is deliberately not enabled here.
/// The HTTPS client additionally rejects redirects and proxy inheritance.
fn approved_chat_url(base_url: &str) -> Result<&'static str, String> {
    match base_url {
        "https://api.openai.com/v1" => Ok("https://api.openai.com/v1/chat/completions"),
        "https://api.deepseek.com" => Ok("https://api.deepseek.com/chat/completions"),
        "https://api.deepseek.com/v1" => Ok("https://api.deepseek.com/v1/chat/completions"),
        "https://generativelanguage.googleapis.com/v1beta/openai" => {
            Ok("https://generativelanguage.googleapis.com/v1beta/openai/chat/completions")
        }
        _ => Err("External chat endpoint is not approved.".into()),
    }
}

pub async fn chat(
    llm: &LlmConfig,
    dump_path: &str,
    user_messages: Vec<ChatMessage>,
    mcp: &McpManager,
) -> Result<ChatResponse, String> {
    require_external_chat_scope()?;
    let url = approved_chat_url(&llm.base_url)?;
    let dialect = ChatDialect::for_approved_url(url)?;
    if llm.api_key.trim().is_empty() {
        return Err("API key is not configured. Open Settings → AI и введите API key.".to_string());
    }

    let client = reqwest::Client::builder()
        .timeout(REQUEST_TIMEOUT)
        .https_only(true)
        .redirect(reqwest::redirect::Policy::none())
        .no_proxy()
        .build()
        .map_err(|_| "External chat HTTP client unavailable.".to_string())?;

    let advertised = build_tool_definitions(mcp);
    let tools: Vec<Value> = advertised.iter().map(|t| t.definition.clone()).collect();
    let mut seen_call_ids = HashSet::new();
    let system = build_system_prompt(dump_path);
    let mut messages: Vec<Value> = Vec::with_capacity(user_messages.len() + 1);
    messages.push(json!({"role": "system", "content": system}));
    for m in &user_messages {
        messages
            .push(serde_json::to_value(m).map_err(|_| "Cannot encode chat message.".to_string())?);
    }

    let mut turns: Vec<ChatTurn> = Vec::new();
    let mut final_text = String::new();
    let mut model = llm.model.clone();

    for _round in 0..MAX_TOOL_ROUNDS {
        let req = build_chat_request(dialect, &llm.model, &messages, &tools);

        let resp = client
            .post(url)
            .bearer_auth(&llm.api_key)
            .json(&req)
            .send()
            .await
            .map_err(|_| "External chat request failed.".to_string())?;

        let status = resp.status();
        // Never echo arbitrary provider response bodies or reqwest/serde
        // details (which may contain credentials, URLs or local data).
        if !status.is_success() {
            return Err(provider_status_error(status.as_u16()));
        }
        let body_text = resp
            .text()
            .await
            .map_err(|_| "External chat response could not be read.".to_string())?;

        let parsed = parse_provider_response(&body_text)?;
        if let Some(m) = &parsed.model {
            model = m.clone();
        }
        let choice = parsed
            .choices
            .first()
            .ok_or_else(|| "no choices in response".to_string())?;

        validate_provider_metadata(dialect, choice)?;
        let tool_calls = choice.message.tool_calls.clone().unwrap_or_default();
        if tool_calls.is_empty() {
            final_text = choice.message.content.clone().unwrap_or_default();
            turns.push(ChatTurn {
                role: "assistant".into(),
                content: final_text.clone(),
                tool_name: None,
                tool_result: None,
            });
            break;
        }

        // Validate the entire round before invoking a single MCP tool. A
        // hidden tool after an advertised one must not cause partial effects.
        let planned = plan_tool_calls(&advertised, &tool_calls, &mut seen_call_ids)?;

        // Persist the validated assistant's tool-call message so the model
        // sees its own decision on the next round.
        messages.push(assistant_continuation(&choice.message));

        for call in planned {
            let result_text = dispatch_tool(mcp, &call).await?;
            turns.push(ChatTurn {
                role: "tool".into(),
                content: String::new(),
                tool_name: Some(format!("{}.{}", call.tool.server, call.tool.name)),
                tool_result: Some(result_text.clone()),
            });
            messages.push(tool_continuation(dialect, &call, result_text));
        }
    }

    if final_text.is_empty() {
        // We exhausted the tool-calling loop without a plain text answer.
        // Push a synthetic final turn so the UI can show "no answer" cleanly.
        final_text =
            "Модель не вернула текстовый ответ после серии вызовов инструментов.".to_string();
        turns.push(ChatTurn {
            role: "assistant".into(),
            content: final_text.clone(),
            tool_name: None,
            tool_result: None,
        });
    }

    Ok(ChatResponse {
        final_text,
        turns,
        model,
    })
}

fn provider_status_error(status: u16) -> String {
    format!("External chat HTTP status {status}.")
}

fn parse_provider_response(body: &str) -> Result<OpenAiResponse, String> {
    let invalid = || "External chat response has an invalid format.".to_string();
    let parsed: OpenAiResponse = serde_json::from_str(body).map_err(|_| invalid())?;
    // A complete single-choice non-streaming tool or text round is required.
    if parsed.choices.len() != 1 {
        return Err(invalid());
    }
    let choice = &parsed.choices[0];
    let message = &choice.message;
    if message.role != "assistant"
        || message.function_call.is_some()
        || message.functions_state_id.is_some()
    {
        return Err("External chat response protocol is not supported.".into());
    }
    let has_calls = message
        .tool_calls
        .as_ref()
        .is_some_and(|calls| !calls.is_empty());
    match (choice.finish_reason.as_str(), has_calls) {
        ("tool_calls", true) => Ok(parsed),
        ("stop", false)
            if message
                .content
                .as_ref()
                .is_some_and(|content| !content.trim().is_empty()) =>
        {
            Ok(parsed)
        }
        _ => Err("External chat response is incomplete or unsupported.".into()),
    }
}

fn validate_provider_metadata(dialect: ChatDialect, choice: &OpenAiChoice) -> Result<(), String> {
    let message = &choice.message;
    let invalid =
        || "External chat continuation metadata is unsupported or incomplete.".to_string();
    if message
        .reasoning_content
        .as_ref()
        .is_some_and(|value| !value.is_empty())
    {
        // Do not silently discard state required by thinking-enabled models.
        return Err(invalid());
    }
    let calls = message.tool_calls.as_deref().unwrap_or_default();
    let metadata = message
        .extra_content
        .iter()
        .chain(calls.iter().filter_map(|call| call.extra_content.as_ref()));
    for extra in metadata {
        if dialect != ChatDialect::Gemini || extra.google.thought_signature.trim().is_empty() {
            return Err(invalid());
        }
    }
    // Narrow Gemini contract: the first function call in each round needs a
    // signature. Do not fabricate a signature or move it to other calls.
    // Some older Gemini models may omit signatures, and are not supported here.
    if dialect == ChatDialect::Gemini
        && calls
            .first()
            .is_some_and(|call| call.extra_content.is_none())
    {
        return Err(invalid());
    }
    Ok(())
}

fn assistant_continuation(message: &OpenAiAssistantMessage) -> Value {
    let mut result = json!({
        "role": "assistant",
        "content": message.content,
        "tool_calls": message.tool_calls,
    });
    if let Some(extra) = &message.extra_content {
        result["extra_content"] = json!(extra);
    }
    result
}

fn tool_continuation(dialect: ChatDialect, call: &PlannedToolCall<'_>, result: String) -> Value {
    let mut message = json!({
        "role": "tool",
        "tool_call_id": call.id,
        "content": result,
    });
    if dialect == ChatDialect::Gemini {
        message["name"] = json!(call.tool.name);
    }
    message
}

#[derive(Debug, Clone)]
struct AdvertisedTool {
    name: &'static str,
    server: &'static str,
    definition: Value,
}

/// A single source of truth for the model's advertised names and dispatch.
/// Only CURATED tools on enabled, running servers are exposed. Server
/// readiness is not provenance; the outer synthetic-scope gate still blocks
/// use until read-only server identities and inputs can be verified.
fn build_tool_definitions(mcp: &McpManager) -> Vec<AdvertisedTool> {
    let running = mcp
        .list()
        .into_iter()
        .filter(|s| s.enabled && matches!(s.status, ServerStatus::Running))
        .map(|s| s.name)
        .collect::<HashSet<_>>();
    advertise_for_servers(&running)
}

fn advertise_for_servers(running: &HashSet<String>) -> Vec<AdvertisedTool> {
    let candidates: &[(&'static str, &'static str, Value)] = &[
        (
            "search_code",
            "1c-code-index",
            json!({
                "type": "function",
                "function": {
                    "name": "search_code",
                    "description": "Full-text search across the indexed BSL and XML dump.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {"type": "string", "description": "Search query."},
                            "limit": {"type": "integer", "description": "Max results (default 10)."}
                        },
                        "required": ["query"]
                    }
                }
            }),
        ),
        (
            "find_symbol",
            "1c-code-index",
            json!({
                "type": "function",
                "function": {
                    "name": "find_symbol",
                    "description": "Find a BSL symbol (function, procedure, variable) by exact name.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "description": "Symbol name."}
                        },
                        "required": ["name"]
                    }
                }
            }),
        ),
        (
            "get_function_context",
            "1c-code-index",
            json!({
                "type": "function",
                "function": {
                    "name": "get_function_context",
                    "description": "Get the full source of a function or procedure by name.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "description": "Function name."}
                        },
                        "required": ["name"]
                    }
                }
            }),
        ),
        (
            "search_1c_help",
            "1c-help-index",
            json!({
                "type": "function",
                "function": {
                    "name": "search_1c_help",
                    "description": "Search the local 1C help (.hbk) index.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {"type": "string", "description": "Help search query."},
                            "limit": {"type": "integer", "description": "Max results."}
                        },
                        "required": ["query"]
                    }
                }
            }),
        ),
        (
            "cf_info",
            "1c-skills",
            json!({
                "type": "function",
                "function": {
                    "name": "cf_info",
                    "description": "Read metadata about the configuration (objects, forms, modules).",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "object_name": {"type": "string", "description": "Optional object name filter."}
                        }
                    }
                }
            }),
        ),
    ];
    candidates
        .iter()
        .filter(|(_, server, _)| running.contains(*server))
        .map(|(name, server, def)| {
            let mut definition = def.clone();
            definition["function"]["parameters"]["additionalProperties"] = json!(false);
            if let Some(properties) = definition
                .pointer_mut("/function/parameters/properties")
                .and_then(Value::as_object_mut)
            {
                for rule in properties.values_mut() {
                    if rule.get("type") == Some(&json!("integer")) {
                        rule["minimum"] = json!(1);
                        rule["maximum"] = json!(100);
                    }
                }
            }
            AdvertisedTool {
                name: *name,
                server: *server,
                definition,
            }
        })
        .collect()
}

/// Existing advertised argument schemas are deliberately small and shallow.
/// Reject duplicate top-level keys instead of accepting a last-wins object.
struct StrictArgs(Value);

impl<'de> Deserialize<'de> for StrictArgs {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        struct UniqueObject;
        impl<'de> Visitor<'de> for UniqueObject {
            type Value = StrictArgs;

            fn expecting(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
                f.write_str("a JSON object with unique keys")
            }

            fn visit_map<M: MapAccess<'de>>(self, mut map: M) -> Result<Self::Value, M::Error> {
                let mut fields = serde_json::Map::new();
                while let Some((key, value)) = map.next_entry::<String, Value>()? {
                    if fields.insert(key, value).is_some() {
                        return Err(serde::de::Error::custom("duplicate key"));
                    }
                }
                Ok(StrictArgs(Value::Object(fields)))
            }
        }
        deserializer.deserialize_map(UniqueObject)
    }
}

fn validated_arguments(tool: &AdvertisedTool, raw: Option<&str>) -> Result<Value, String> {
    let invalid = || "MCP tool arguments are invalid.".to_string();
    let StrictArgs(args) = serde_json::from_str(raw.ok_or_else(invalid)?).map_err(|_| invalid())?;
    let values = args.as_object().ok_or_else(invalid)?;
    let schema = &tool.definition["function"]["parameters"];
    let properties = schema["properties"].as_object().ok_or_else(invalid)?;
    if let Some(required) = schema["required"].as_array() {
        for name in required {
            if !values.contains_key(name.as_str().ok_or_else(invalid)?) {
                return Err(invalid());
            }
        }
    }
    for (name, value) in values {
        let rule = properties.get(name).ok_or_else(invalid)?;
        let allowed = match rule["type"].as_str() {
            Some("string") => value.as_str().is_some(),
            Some("integer") => value.as_u64().is_some_and(|n| (1..=100).contains(&n)),
            _ => false,
        };
        if !allowed {
            return Err(invalid());
        }
    }
    Ok(args)
}

#[derive(Debug)]
struct PlannedToolCall<'a> {
    id: &'a str,
    tool: &'a AdvertisedTool,
    args: Value,
}

fn plan_tool_calls<'a>(
    advertised: &'a [AdvertisedTool],
    calls: &'a [OpenAiToolCall],
    seen: &mut HashSet<String>,
) -> Result<Vec<PlannedToolCall<'a>>, String> {
    let denied = || "MCP tool call is not advertised or invalid.".to_string();
    let mut current = HashSet::new();
    let mut plan = Vec::with_capacity(calls.len());
    for call in calls {
        if call.kind != "function"
            || call.id.trim().is_empty()
            || seen.contains(&call.id)
            || !current.insert(call.id.clone())
        {
            return Err(denied());
        }
        let function = call.function.as_ref().ok_or_else(denied)?;
        // Exact name equality. No aliases, composites, arbitrary server
        // names, or fallback mapping; the selected tool carries its target.
        let tool = advertised
            .iter()
            .find(|tool| tool.name == function.name.as_str())
            .ok_or_else(denied)?;
        let args = validated_arguments(tool, function.arguments.as_deref())?;
        plan.push(PlannedToolCall {
            id: &call.id,
            tool,
            args,
        });
    }
    seen.extend(current);
    Ok(plan)
}

async fn dispatch_tool(mcp: &McpManager, call: &PlannedToolCall<'_>) -> Result<String, String> {
    let tool = call.tool;
    if !mcp
        .list()
        .iter()
        .any(|s| s.name == tool.server && s.enabled && matches!(s.status, ServerStatus::Running))
    {
        return Err("Advertised MCP tool is no longer available.".into());
    }
    let raw = mcp
        .call_tool(tool.server, tool.name, call.args.clone())
        .await
        .map_err(|_| "Advertised MCP tool failed.".to_string())?;
    sanitize_tool_result(&raw)
}

fn sanitize_tool_result(raw: &Value) -> Result<String, String> {
    if raw.is_null()
        || raw
            .get("isError")
            .is_some_and(|flag| flag.as_bool() != Some(false))
    {
        // An MCP error's content may include stderr, paths or credentials.
        // Abort the chat, do not put it in a ChatTurn or replay to provider.
        return Err("Advertised MCP tool returned an error.".into());
    }
    let text = serde_json::to_string_pretty(raw)
        .map_err(|_| "Cannot encode MCP tool result.".to_string())?;
    Ok(truncate(&text, 8000))
}

fn truncate(s: &str, max: usize) -> String {
    if s.len() <= max {
        s.to_string()
    } else {
        let mut end = max;
        while !s.is_char_boundary(end) {
            end -= 1;
        }
        format!("{}…(truncated)", &s[..end])
    }
}

#[cfg(test)]
mod policy_tests {
    use super::*;

    fn available(names: &[&str]) -> Vec<AdvertisedTool> {
        advertise_for_servers(&names.iter().map(|name| name.to_string()).collect())
    }

    fn call(id: &str, name: &str, arguments: &str) -> OpenAiToolCall {
        OpenAiToolCall {
            id: id.into(),
            kind: "function".into(),
            function: Some(OpenAiFunction {
                name: name.into(),
                arguments: Some(arguments.into()),
            }),
            extra_content: None,
        }
    }

    #[test]
    fn prompt_does_not_disclose_dump_path() {
        let sentinel = "SENTINEL-PRIVATE-PATH";
        assert!(!build_system_prompt(&format!(r"C:\Private\{sentinel}")).contains(sentinel));
        assert_eq!(build_system_prompt("/home/synthetic"), SYSTEM_PROMPT_RU);
    }

    #[tokio::test]
    async fn chat_entrypoint_denied_without_trusted_synthetic_scope() {
        let llm = LlmConfig {
            api_key: "fake-test-key-not-real".into(),
            base_url: "not-an-endpoint".into(),
            model: "fake-model".into(),
            ..Default::default()
        };
        let mcp = McpManager::new(std::env::temp_dir());
        let result = chat(&llm, "SENTINEL-PRIVATE-PATH", Vec::new(), &mcp).await;
        let err = result.unwrap_err();
        assert_eq!(err, require_external_chat_scope().unwrap_err());
        assert!(mcp
            .list()
            .iter()
            .all(|s| !matches!(s.status, ServerStatus::Running)));
    }

    #[test]
    fn endpoint_matches_exact_origin_and_path_only() {
        assert_eq!(
            approved_chat_url("https://api.deepseek.com/v1").unwrap(),
            "https://api.deepseek.com/v1/chat/completions"
        );
        for rejected in [
            "https://api.deepseek.com.evil.invalid/v1",
            "https://api.deepseek.com:443/v1",
            "https://api.deepseek.com@evil.invalid/v1",
            "https://api.deepseek.com/v1?token=TEST",
            "https://api.deepseek.com/v1#TEST",
            "https://api.deepseek.com/v1/../../other",
            "https://api.deepseek.com/v1/",
            "http://api.deepseek.com/v1",
            "http://127.0.0.1:18787",
            "https://api.giga.chat/api/v1",
            "https://evil.invalid",
        ] {
            assert!(approved_chat_url(rejected).is_err(), "{rejected}");
        }
    }

    #[test]
    fn advertisement_is_curated_and_running_only() {
        let advertised = available(&["1c-code-index", "mock-custom", "1c-ibcmd"]);
        let names = advertised.iter().map(|t| t.name).collect::<Vec<_>>();
        assert_eq!(
            names,
            vec!["search_code", "find_symbol", "get_function_context"]
        );
        for tool in advertised {
            assert_eq!(
                tool.definition["function"]["name"].as_str(),
                Some(tool.name)
            );
            assert_eq!(tool.server, "1c-code-index");
            assert_eq!(
                tool.definition["function"]["parameters"]["additionalProperties"],
                json!(false)
            );
        }
    }

    #[test]
    fn reject_unadvertised_composites_and_partial_rounds() {
        let advertised = available(&["1c-code-index"]);
        for hidden in [
            "1c-code-index.find_symbol",
            "mock-custom.hidden",
            "1c-ibcmd.run",
            "search_1c_help",
            "find_symbol ",
            "FIND_SYMBOL",
        ] {
            let calls = [
                call("call1", "find_symbol", r#"{"name":"x"}"#),
                call("call2", hidden, "{}"),
            ];
            let mut seen = HashSet::new();
            assert!(
                plan_tool_calls(&advertised, &calls, &mut seen).is_err(),
                "{hidden}"
            );
            assert!(seen.is_empty(), "invalid round must not advance execution");
        }
    }

    #[test]
    fn reject_bad_arguments_and_duplicate_call_ids() {
        let advertised = available(&["1c-code-index"]);
        for bad in [
            "not JSON",
            "[]",
            "{}",
            r#"{"query":1}"#,
            r#"{"query":"x","bad":"TEST"}"#,
            r#"{"query":"x","query":"y"}"#,
            r#"{"query":"x","limit":0}"#,
            r#"{"query":"x","limit":101}"#,
            r#"{"query":"x","limit":true}"#,
        ] {
            let calls = [call("c1", "search_code", bad)];
            let mut seen = HashSet::new();
            assert!(
                plan_tool_calls(&advertised, &calls, &mut seen).is_err(),
                "{bad}"
            );
        }
        let calls = [
            call("dup", "search_code", r#"{"query":"x"}"#),
            call("dup", "find_symbol", r#"{"name":"x"}"#),
        ];
        let mut seen = HashSet::new();
        assert!(plan_tool_calls(&advertised, &calls, &mut seen).is_err());
        assert!(seen.is_empty());
        let good = [call("dup", "search_code", r#"{"query":"x","limit":10}"#)];
        let plan = plan_tool_calls(&advertised, &good, &mut seen).unwrap();
        assert_eq!(plan[0].tool.server, "1c-code-index");
        assert_eq!(plan[0].tool.name, "search_code");
        assert_eq!(plan[0].args, json!({"query":"x","limit":10}));
        assert!(plan_tool_calls(&advertised, &good, &mut seen).is_err());
    }

    #[test]
    fn reject_malformed_call_fields() {
        let advertised = available(&["1c-code-index"]);
        let mut malformed = call("", "find_symbol", r#"{"name":"x"}"#);
        let mut seen = HashSet::new();
        assert!(plan_tool_calls(&advertised, &[malformed.clone()], &mut seen).is_err());
        malformed.id = "c1".into();
        malformed.kind = "custom".into();
        assert!(plan_tool_calls(&advertised, &[malformed.clone()], &mut seen).is_err());
        malformed.kind = "function".into();
        malformed.function = None;
        assert!(plan_tool_calls(&advertised, &[malformed], &mut seen).is_err());
    }

    #[test]
    fn provider_and_mcp_errors_are_redacted() {
        let secret = "SENTINEL-SECRET";
        let body = format!(r#"{{"choices":"{secret}"}}"#);
        assert!(!parse_provider_response(&body).unwrap_err().contains(secret));
        assert_eq!(provider_status_error(401), "External chat HTTP status 401.");
        let raw = json!({"isError":true,"content":[{"text":secret}]});
        assert!(!sanitize_tool_result(&raw).unwrap_err().contains(secret));
        assert!(sanitize_tool_result(&json!({"isError":"true","content":secret})).is_err());
        assert!(sanitize_tool_result(&Value::Null).is_err());
        assert!(
            sanitize_tool_result(&json!({"isError":false,"content":[{"text":"synthetic"}]}))
                .unwrap()
                .contains("synthetic")
        );
    }

    #[tokio::test]
    async fn real_mcp_dispatch_uses_only_advertised_snapshot() {
        // Local fake stdio process, no network or real configuration.
        let manager = McpManager::new(std::env::temp_dir());
        let mut cfg = crate::config::CockpitConfig::default();
        let python = std::env::var("PYTHON").unwrap_or_else(|_| "python".to_string());
        cfg.servers.insert("1c-code-index".into(), crate::config::ServerConfig {
            enabled: true, command: python,
            args: vec!["-u".into(), "-c".into(), r#"import json,sys
calls=0
for line in sys.stdin:
 req=json.loads(line)
 calls+=1
 print(json.dumps({"jsonrpc":"2.0","id":req["id"],"result":{"count":calls,"called":req["params"]["name"]}}),flush=True)
"#.into()],
            env: Default::default(),
        });
        let custom = cfg.servers.get("1c-code-index").unwrap().clone();
        cfg.servers.insert("mock-custom".into(), custom);
        manager.refresh_from_config(&cfg);
        manager.start_server("1c-code-index").await.unwrap();
        manager.start_server("mock-custom").await.unwrap();
        let advertised = build_tool_definitions(&manager);
        let mut seen = HashSet::new();
        let bad = [
            call("a", "find_symbol", r#"{"name":"x"}"#),
            call("b", "mock-custom.hidden", "{}"),
        ];
        assert!(plan_tool_calls(&advertised, &bad, &mut seen).is_err());
        // After rejected batch, the fake stdio's first successful request
        // must still be count=1; no partial dispatch of the first call.
        let good = [call("a", "find_symbol", r#"{"name":"x"}"#)];
        let plan = plan_tool_calls(&advertised, &good, &mut seen).unwrap();
        let text = dispatch_tool(&manager, &plan[0]).await.unwrap();
        let parsed: Value = serde_json::from_str(&text).unwrap();
        assert_eq!(parsed["count"], 1);
        assert_eq!(parsed["called"], "find_symbol");
        manager.stop("1c-code-index").unwrap();
        assert!(dispatch_tool(&manager, &plan[0]).await.is_err());
        manager.stop("mock-custom").unwrap();
    }
}

// Synthetic wire fixtures: no provider or account is contacted.
#[cfg(test)]
mod protocol_contract_tests {
    use super::*;

    const GEMINI_WIRE: &str = r#"{"model":"gemini-3-fixture","choices":[{"finish_reason":"tool_calls","message":{"role":"assistant","content":null,"tool_calls":[{"id":"fixture-1","type":"function","function":{"name":"find_symbol","arguments":"{\"name\":\"Проба\"}"},"extra_content":{"google":{"thought_signature":"synthetic-A+/="}}},{"id":"fixture-2","type":"function","function":{"name":"find_symbol","arguments":"{\"name\":\"ДругаяПроба\"}"}}]}}]}"#;

    #[test]
    fn gemini_preserves_signature_on_original_call() {
        let parsed = parse_provider_response(GEMINI_WIRE).unwrap();
        let calls = parsed.choices[0].message.tool_calls.as_ref().unwrap();
        let output = json!(calls);
        assert_eq!(
            output[0]["extra_content"]["google"]["thought_signature"],
            json!("synthetic-A+/=")
        );
        assert!(output[1].get("extra_content").is_none());
    }

    #[test]
    fn reject_truncated_and_inconsistent_completions() {
        for wire in [
            r#"{"choices":[{"finish_reason":"length","message":{"role":"assistant","content":"partial"}}]}"#,
            r#"{"choices":[{"finish_reason":"content_filter","message":{"role":"assistant","content":"partial"}}]}"#,
            r#"{"choices":[{"finish_reason":"tool_calls","message":{"role":"assistant","content":"no calls"}}]}"#,
            r#"{"choices":[{"finish_reason":"stop","message":{"role":"assistant","content":"   "}}]}"#,
        ] {
            assert!(parse_provider_response(wire).is_err());
        }
    }

    #[test]
    fn gigachat_v1_native_call_is_not_an_empty_success() {
        let wire = r#"{"choices":[{"finish_reason":"function_call","message":{"role":"assistant","content":"","functions_state_id":"SYNTHETIC-STATE","function_call":{"name":"find_symbol","arguments":{"name":"Проба"}}}}]}"#;
        assert!(parse_provider_response(wire).is_err());
        // Even text with native state cannot enter the OpenAI-compatible loop.
        let mixed = r#"{"choices":[{"finish_reason":"stop","message":{"role":"assistant","content":"Native result","functions_state_id":"SYNTHETIC-STATE"}}]}"#;
        assert!(parse_provider_response(mixed).is_err());
    }
}

#[cfg(test)]
mod provider_round_tests {
    use super::*;

    #[test]
    fn request_options_are_endpoint_bound_not_model_name_bound() {
        for (base, model, thinking) in [
            ("https://api.deepseek.com", "deepseek-fixture", true),
            ("https://api.deepseek.com/v1", "custom-alias-fixture", true),
            ("https://api.openai.com/v1", "deepseek-name-spoof", false),
            (
                "https://generativelanguage.googleapis.com/v1beta/openai",
                "gemini-fixture",
                false,
            ),
        ] {
            let dialect = ChatDialect::for_approved_url(approved_chat_url(base).unwrap()).unwrap();
            let message = json!({"role":"user","content":"synthetic"});
            for tools in [
                vec![],
                vec![json!({"type":"function","function":{"name":"find_symbol"}})],
            ] {
                let output = json!(build_chat_request(
                    dialect,
                    model,
                    &[message.clone()],
                    &tools
                ));
                assert_eq!(output["model"], model);
                assert_eq!(output["messages"], json!([message]));
                assert_eq!(
                    output.get("thinking"),
                    thinking.then_some(&json!({"type":"disabled"}))
                );
                assert_eq!(output.get("tools").is_some(), !tools.is_empty());
                assert_eq!(output.get("tool_choice").is_some(), !tools.is_empty());
            }
        }
        // In particular, native OAuth credentials are never treated as an
        // OpenAI Bearer key based on a model name or permissive URL prefix.
        assert!(approved_chat_url("https://api.giga.chat/v1").is_err());
        assert!(
            ChatDialect::for_approved_url("https://api.giga.chat/v1/chat/completions").is_err()
        );
    }

    fn call(id: &str, name: &str, signature: Option<&str>) -> Value {
        let mut wire = json!({
            "id": id, "type": "function",
            "function": {"name": name, "arguments": r#"{"name":"Проба"}"#}
        });
        if let Some(signature) = signature {
            wire["extra_content"] = json!({"google":{"thought_signature":signature}});
        }
        wire
    }

    fn response(calls: Vec<Value>) -> Value {
        json!({"choices":[{"finish_reason":"tool_calls","message":{
            "role":"assistant", "content":null,"tool_calls":calls
        }}]})
    }

    fn advertised() -> Vec<AdvertisedTool> {
        advertise_for_servers(&HashSet::from(["1c-code-index".into()]))
    }

    #[test]
    fn gemini_two_round_fixture_preserves_signature_attachment_and_call_order() {
        let mut history = vec![json!({"role":"user","content":"synthetic"})];
        let mut seen = HashSet::new();
        let advertised = advertised();
        let tools = advertised
            .iter()
            .map(|tool| tool.definition.clone())
            .collect::<Vec<_>>();
        let first_calls = vec![
            call("a", "find_symbol", Some("opaque-A+/=")),
            call("b", "find_symbol", None),
        ];
        let second_calls = vec![call("c", "find_symbol", Some("opaque-C+/="))];
        for calls in [first_calls.clone(), second_calls.clone()] {
            let mut wire = response(calls.clone());
            wire["choices"][0]["message"]["extra_content"] =
                json!({"google":{"thought_signature":"opaque-message+/="}});
            let parsed = parse_provider_response(&wire.to_string()).unwrap();
            let choice = &parsed.choices[0];
            validate_provider_metadata(ChatDialect::Gemini, choice).unwrap();
            let planned = plan_tool_calls(
                &advertised,
                choice.message.tool_calls.as_ref().unwrap(),
                &mut seen,
            )
            .unwrap();
            history.push(assistant_continuation(&choice.message));
            for call in planned {
                history.push(tool_continuation(
                    ChatDialect::Gemini,
                    &call,
                    "{\"synthetic\":true}".into(),
                ));
            }
        }
        let req = json!(build_chat_request(
            ChatDialect::Gemini,
            "gemini-fixture",
            &history,
            &tools
        ));
        let messages = req["messages"].as_array().unwrap();
        assert_eq!(messages[1]["tool_calls"], json!(first_calls));
        assert_eq!(
            messages[1]["extra_content"]["google"]["thought_signature"],
            "opaque-message+/="
        );
        assert_eq!(messages[1]["content"], Value::Null);
        assert_eq!(messages[4]["tool_calls"], json!(second_calls));
        assert_eq!(messages[2]["tool_call_id"], "a");
        assert_eq!(messages[3]["tool_call_id"], "b");
        assert_eq!(messages[5]["tool_call_id"], "c");
        assert_eq!(messages[5]["name"], "find_symbol");
        assert_eq!(messages[5]["content"], r#"{"synthetic":true}"#);
        assert!(req.get("thinking").is_none());
    }

    #[test]
    fn unexpected_or_missing_provider_state_fails_before_tool_planning() {
        let mut fixtures = vec![
            (
                ChatDialect::Gemini,
                response(vec![call("a", "find_symbol", None)]),
            ),
            (
                ChatDialect::Gemini,
                response(vec![call("a", "find_symbol", Some(""))]),
            ),
            (
                ChatDialect::DeepSeek,
                response(vec![call("a", "find_symbol", Some("opaque"))]),
            ),
            (
                ChatDialect::OpenAi,
                response(vec![call("a", "find_symbol", Some("opaque"))]),
            ),
        ];
        let mut reasoning = response(vec![call("a", "find_symbol", None)]);
        reasoning["choices"][0]["message"]["reasoning_content"] =
            json!("SENTINEL-UNEXPECTED-REASONING");
        fixtures.push((ChatDialect::DeepSeek, reasoning));
        for (dialect, fixture) in fixtures {
            let parsed = parse_provider_response(&fixture.to_string()).unwrap();
            let err = validate_provider_metadata(dialect, &parsed.choices[0]).unwrap_err();
            assert!(!err.contains("SENTINEL"));
            assert!(!err.contains("opaque"));
            assert!(!format!("{parsed:?}").contains("SENTINEL"));
        }
        // Extra content must be structured exactly, not a place to tunnel
        // arbitrary fields into a subsequent provider request.
        let mut malformed = response(vec![call("a", "find_symbol", Some("opaque"))]);
        malformed["choices"][0]["message"]["tool_calls"][0]["extra_content"]["google"]["unknown"] =
            json!("SENTINEL");
        assert!(!parse_provider_response(&malformed.to_string())
            .unwrap_err()
            .contains("SENTINEL"));
        let duplicate = response(vec![call("a", "find_symbol", Some("opaque"))])
            .to_string()
            .replace(
                r#""thought_signature":"opaque""#,
                r#""thought_signature":"opaque","thought_signature":"duplicate""#,
            );
        assert!(parse_provider_response(&duplicate).is_err());
    }

    #[test]
    fn valid_metadata_cannot_bypass_the_advertised_tool_contract() {
        let wire = response(vec![
            call("a", "find_symbol", Some("opaque")),
            call("b", "hidden_tool", None),
        ]);
        let parsed = parse_provider_response(&wire.to_string()).unwrap();
        let choice = &parsed.choices[0];
        validate_provider_metadata(ChatDialect::Gemini, choice).unwrap();
        let mut seen = HashSet::new();
        assert!(plan_tool_calls(
            &advertised(),
            choice.message.tool_calls.as_ref().unwrap(),
            &mut seen
        )
        .is_err());
        assert!(seen.is_empty());
    }

    #[test]
    fn deepseek_nonthinking_fixture_continues_with_results_and_plain_answer() {
        let dialect = ChatDialect::DeepSeek;
        let parsed =
            parse_provider_response(&response(vec![call("ds-a", "find_symbol", None)]).to_string())
                .unwrap();
        let choice = &parsed.choices[0];
        validate_provider_metadata(dialect, choice).unwrap();
        let advertised = advertised();
        let mut seen = HashSet::new();
        let plan = plan_tool_calls(
            &advertised,
            choice.message.tool_calls.as_ref().unwrap(),
            &mut seen,
        )
        .unwrap();
        let history = vec![
            json!({"role":"user","content":"synthetic"}),
            assistant_continuation(&choice.message),
            tool_continuation(dialect, &plan[0], "synthetic answer".into()),
        ];
        let tools = advertised
            .iter()
            .map(|t| t.definition.clone())
            .collect::<Vec<_>>();
        let next = json!(build_chat_request(
            dialect,
            "deepseek-fixture",
            &history,
            &tools
        ));
        assert_eq!(next["thinking"], json!({"type":"disabled"}));
        assert_eq!(next["messages"][1]["tool_calls"][0]["id"], "ds-a");
        assert_eq!(next["messages"][2]["tool_call_id"], "ds-a");
        assert!(next["messages"][1].get("reasoning_content").is_none());
        assert!(next["messages"][2].get("name").is_none());
        let final_wire = r#"{"choices":[{"finish_reason":"stop","message":{"role":"assistant","content":"Synthetic final."}}]}"#;
        let final_parsed = parse_provider_response(final_wire).unwrap();
        validate_provider_metadata(dialect, &final_parsed.choices[0]).unwrap();
        assert_eq!(
            final_parsed.choices[0].message.content.as_deref(),
            Some("Synthetic final.")
        );
    }

    #[test]
    fn contradictory_role_finish_or_choices_cannot_create_a_tool_plan() {
        let proper_call = response(vec![call("a", "find_symbol", None)]);
        for reason in ["stop", "length", "content_filter", "aborted", "unknown"] {
            let mut wire = proper_call.clone();
            wire["choices"][0]["finish_reason"] = json!(reason);
            assert!(parse_provider_response(&wire.to_string()).is_err());
        }
        for role in ["user", "tool", "system"] {
            let mut wire = proper_call.clone();
            wire["choices"][0]["message"]["role"] = json!(role);
            assert!(parse_provider_response(&wire.to_string()).is_err());
        }
        let mut multiple = proper_call.clone();
        multiple["choices"]
            .as_array_mut()
            .unwrap()
            .push(proper_call["choices"][0].clone());
        assert!(parse_provider_response(&multiple.to_string()).is_err());
        let mut missing = proper_call;
        missing["choices"][0]
            .as_object_mut()
            .unwrap()
            .remove("finish_reason");
        assert!(parse_provider_response(&missing.to_string()).is_err());
    }
}
