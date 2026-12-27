//! Writes one record per request to a model.

use std::sync::Arc;

use chrono::Utc;
use core_ai::{CallEnd, CallLog, ErrorKind, Finish};
use core_domain::{AiCall, AiCallStatus, ModelPrices, RunsOn};
use core_storage::Storage;
use uuid::Uuid;

pub(crate) struct RunLog {
    pub storage: Arc<Storage>,
    /// What all calls of this step have in common.
    pub call: AiCall,
    pub prices: ModelPrices,
}

impl CallLog for RunLog {
    fn start(&self) -> Result<String, String> {
        let call = AiCall {
            id: Uuid::new_v4().to_string(),
            started_at: Utc::now(),
            ..self.call.clone()
        };
        self.storage
            .start_ai_call(&call)
            .map_err(|err| err.to_string())?;
        Ok(call.id)
    }

    fn finish(&self, id: &str, end: CallEnd<'_>) {
        let status = match (end.error.map(|e| &e.kind), end.finish) {
            (None, Some(Finish::Refused { .. })) => AiCallStatus::Refused,
            (None, _) => AiCallStatus::Done,
            (Some(ErrorKind::Cancelled), _) => AiCallStatus::Stopped,
            (Some(ErrorKind::Refused), _) => AiCallStatus::Refused,
            (Some(_), _) if end.first_output.is_some() => AiCallStatus::CutOff,
            (Some(_), _) => AiCallStatus::Failed,
        };
        // A request that was turned away before any work isn't charged for.
        let turned_away = end.first_output.is_none()
            && matches!(
                end.error.map(|e| &e.kind),
                Some(
                    ErrorKind::RateLimited { .. }
                        | ErrorKind::Unreachable
                        | ErrorKind::KeyRefused
                        | ErrorKind::NeedsAction
                        | ErrorKind::Refused
                        | ErrorKind::Fatal
                )
            );
        let calculated_cost = if self.call.runs_on == RunsOn::OwnDevice || turned_away {
            Some(0.0)
        } else {
            self.prices.cost(end.usage)
        };
        let call = AiCall {
            id: id.to_string(),
            status,
            error: end.error.map(|e| e.message.clone()),
            host: end.host.map(str::to_string),
            usage: end.usage.clone(),
            calculated_cost,
            first_output_ms: end.first_output.map(|d| d.as_millis() as u64),
            duration_ms: Some(end.duration.as_millis() as u64),
            ..self.call.clone()
        };
        if let Err(err) = self.storage.finish_ai_call(&call) {
            tracing::error!("could not finish the record of an AI call: {err}");
        }
    }
}
