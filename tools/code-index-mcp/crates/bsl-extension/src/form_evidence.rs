// Shared evidence contract for form handlers stored in metadata_forms.
// A syntactically valid JSON row and a "found" marker are not, by themselves,
// proof of a definition (and no static row proves runtime execution).
use serde_json::{json, Value};

pub(crate) struct FormEvidence {
    pub handlers: Vec<Value>,
    pub complete: bool,
    pub corrupt: bool,
}

fn known_owner(owner: Option<&str>) -> bool {
    owner.is_some_and(|s| s.is_empty() || !s.trim().is_empty())
}

fn relative_path(value: &Value) -> bool {
    value.as_str().is_some_and(|s| {
        !s.contains(['\\', ':'])
            && !s.chars().any(char::is_control)
            && s.split('/')
                .all(|part| !part.is_empty() && part != "." && part != "..")
    })
}

fn positive_range(value: &Value) -> bool {
    matches!(
        (value["start_line"].as_u64(), value["end_line"].as_u64()),
        (Some(start), Some(end)) if start > 0 && end >= start
    )
}

fn evidence_status(owner: Option<&str>, h: &Value) -> Option<&'static str> {
    if !known_owner(owner)
        || h["owner"].as_str() != owner
        || !["event", "handler"]
            .iter()
            .all(|key| h[*key].as_str().is_some_and(|s| !s.trim().is_empty()))
        || !relative_path(&h["source_path"])
        || !positive_range(&h["declaration_range"])
    {
        return None;
    }
    match h["body_status"].as_str() {
        Some("found")
            if h["body_coverage"] == "complete"
                && h["definition_proven"] == true
                && relative_path(&h["module_path"])
                && positive_range(&h["body_range"]) =>
        {
            Some("found")
        }
        Some("absent")
            if h["body_coverage"] == "complete"
                && h["definition_proven"] == false
                && relative_path(&h["module_path"])
                && h.get("body_range").is_some_and(Value::is_null) =>
        {
            Some("absent")
        }
        Some("unknown") => Some("unknown"),
        _ => None,
    }
}

pub(crate) fn definition_proven(owner: Option<&str>, h: &Value) -> bool {
    evidence_status(owner, h) == Some("found")
}

pub(crate) fn normalize_handlers(owner: Option<&str>, raw: Option<&str>) -> FormEvidence {
    let Some(items) = raw.and_then(|s| serde_json::from_str::<Vec<Value>>(s).ok()) else {
        return FormEvidence {
            handlers: Vec::new(),
            complete: false,
            corrupt: true,
        };
    };
    let mut out = FormEvidence {
        handlers: Vec::with_capacity(items.len()),
        complete: known_owner(owner),
        corrupt: false,
    };
    for mut item in items {
        let status = evidence_status(owner, &item);
        let owner_matches = known_owner(owner) && item["owner"].as_str() == owner;
        let Some(obj) = item.as_object_mut() else {
            out.corrupt = true;
            out.complete = false;
            continue;
        };
        if status.is_none() {
            out.corrupt = true;
        }
        if !owner_matches {
            // Do not silently assign a conflicting/missing owner.
            obj.insert("owner".into(), Value::Null);
        }
        let status = status.unwrap_or("unknown");
        if status != "found" {
            out.complete = false;
            obj.insert("body_range".into(), Value::Null);
        }
        obj.insert("body_status".into(), json!(status));
        obj.insert(
            "body_coverage".into(),
            json!(if status == "unknown" {
                "incomplete"
            } else {
                "complete"
            }),
        );
        obj.insert("definition_proven".into(), json!(status == "found"));
        obj.insert("execution_proven".into(), json!(false));
        obj.insert("execution_order_known".into(), json!(false));
        out.handlers.push(item);
    }
    out
}
