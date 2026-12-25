// Shared evidence contract for form handlers stored in metadata_forms.
// A syntactically valid JSON row and a "found" marker are not, by themselves,
// proof of a definition (and no static row proves runtime execution).
// Paths must belong to the same owner/object/form as the row: evidence
// borrowed from another owner, object or form is refused (unknown), never
// silently promoted.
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

/// Owner prefix encoded in a form path: segments before
/// `<Folder>/<Object>/Forms/<Form>/`, with a trailing EDT `src` stripped.
/// Returns the prefix and the form directory (up to `Forms/<Form>`).
fn path_identity<'a>(
    path: &'a str,
    folder: &str,
    object: &str,
    form: &str,
) -> Option<(String, Vec<&'a str>)> {
    let segs: Vec<&str> = path.split('/').collect();
    // owner_full_name may carry the singular type (Catalog.X) while the
    // path carries the dump folder (Catalogs/X).
    let folder_matches = |seg: &str| {
        seg == folder
            || seg.strip_suffix('s') == Some(folder)
            || folder.strip_suffix('s') == Some(seg)
    };
    let idx = segs
        .windows(4)
        .position(|w| folder_matches(w[0]) && w[1] == object && w[2] == "Forms" && w[3] == form)?;
    let mut prefix: Vec<&str> = segs[..idx].to_vec();
    if prefix.last() == Some(&"src") {
        prefix.pop();
    }
    Some((prefix.join("/"), segs[..idx + 4].to_vec()))
}

/// The path prefix must prove the row owner. Base layouts encode the owner
/// as `` or `base`; every other owner must appear verbatim. An ambiguous
/// prefix (e.g. a separate EDT root whose owner is a configuration name
/// absent from the path) is refused, not guessed.
fn prefix_proves_owner(prefix: &str, owner: &str) -> bool {
    if owner.is_empty() {
        prefix.is_empty() || prefix == "base"
    } else {
        prefix == owner
    }
}

fn paths_belong(
    owner: &str,
    owner_full_name: &str,
    form_name: &str,
    h: &Value,
    need_module: bool,
) -> bool {
    let Some((folder, object)) = owner_full_name.split_once('.') else {
        return false;
    };
    let Some(source) = h["source_path"].as_str() else {
        return false;
    };
    if !matches!(
        source.rsplit('/').next(),
        Some("Form.form") | Some("Form.xml")
    ) {
        return false;
    }
    let Some((prefix, form_dir)) = path_identity(source, folder, object, form_name) else {
        return false;
    };
    if !prefix_proves_owner(&prefix, owner) {
        return false;
    }
    if !need_module {
        return true;
    }
    let Some(module) = h["module_path"].as_str() else {
        return false;
    };
    if module.rsplit('/').next() != Some("Module.bsl") {
        return false;
    }
    let Some((mprefix, mform_dir)) = path_identity(module, folder, object, form_name) else {
        return false;
    };
    // Declaration and body must come from the same form directory.
    mprefix == prefix && mform_dir == form_dir
}

fn evidence_status(
    owner: Option<&str>,
    owner_full_name: &str,
    form_name: &str,
    h: &Value,
) -> Option<&'static str> {
    let owner = owner.filter(|_| known_owner(owner))?;
    if h["owner"].as_str() != Some(owner)
        || !["event", "handler"]
            .iter()
            .all(|key| h[*key].as_str().is_some_and(|s| !s.trim().is_empty()))
        || !relative_path(&h["source_path"])
        || !positive_range(&h["declaration_range"])
        || !paths_belong(owner, owner_full_name, form_name, h, false)
    {
        return None;
    }
    match h["body_status"].as_str() {
        Some("found")
            if h["body_coverage"] == "complete"
                && h["definition_proven"] == true
                && relative_path(&h["module_path"])
                && positive_range(&h["body_range"])
                && paths_belong(owner, owner_full_name, form_name, h, true) =>
        {
            Some("found")
        }
        Some("absent")
            if h["body_coverage"] == "complete"
                && h["definition_proven"] == false
                && relative_path(&h["module_path"])
                && h.get("body_range").is_some_and(Value::is_null)
                && paths_belong(owner, owner_full_name, form_name, h, true) =>
        {
            Some("absent")
        }
        Some("unknown") => Some("unknown"),
        _ => None,
    }
}

pub(crate) fn definition_proven(
    owner: Option<&str>,
    owner_full_name: &str,
    form_name: &str,
    h: &Value,
) -> bool {
    evidence_status(owner, owner_full_name, form_name, h) == Some("found")
}

pub(crate) fn normalize_handlers(
    owner: Option<&str>,
    owner_full_name: &str,
    form_name: &str,
    raw: Option<&str>,
) -> FormEvidence {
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
        let status = evidence_status(owner, owner_full_name, form_name, &item);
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
