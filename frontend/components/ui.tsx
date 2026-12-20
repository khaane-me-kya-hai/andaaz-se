import type { ReactNode } from "react";
import type { QuantityTip } from "../lib/workflow";
import type { Job, Stage } from "../lib/contracts";

export function Notice({ children, error = false }: { children: ReactNode; error?: boolean }) {
  return <p className={error ? "notice error" : "notice"} role={error ? "alert" : "status"}>{children}</p>;
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="empty">{children}</p>;
}

export function PageHeading({ eyebrow, title, children }: { eyebrow: string; title: string; children?: ReactNode }) {
  return <header className="page-heading">
    <span className="eyebrow">{eyebrow}</span>
    <h1>{title}</h1>
    {children}
  </header>;
}

export function label(value: string) {
  return value.replaceAll("_", " ");
}

export function dateLabel(date: string) {
  return new Intl.DateTimeFormat("en", { dateStyle: "medium" }).format(new Date(date));
}

const stageNames: Record<Stage, string> = {
  queued: "Queued", preprocessing: "Video preprocessing", transcribing: "Speech extraction",
  analyzing_visuals: "Visual extraction", aligning: "Evidence alignment",
  retrieving_evidence: "Adaptive evidence retrieval", extracting: "Knowledge extraction",
  validating: "CookGraph construction and TacitVerify validation", awaiting_clarification: "Awaiting expert clarification",
  completed: "Draft validated", failed: "Processing failed",
};
export const stageName = (stage: Stage) => stageNames[stage];

export function JobFailure({ job }: { job: Job }) {
  return <Notice error>
    {job.error_message ?? "The video could not be processed."}
    {job.error_code && <> ({job.error_code})</>}
    {job.retryable ? " You can retry this job." : " This job cannot be retried."}
  </Notice>;
}

export function SuggestedAmount({ tip, language = "en" }: {
  tip: QuantityTip; language?: "en" | "hi" | "hinglish";
}) {
  return <aside className="amount-tip">
    <span className="tip-label"><span aria-hidden="true">✦ </span>{language === "hi" ? "AI का सुझाव" : "AI suggestion"}</span>
    <mark>{tip[language]}</mark>
    <a href={tip.source} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer">
      {language === "hi" ? "संदर्भ रेसिपी ↗" : "Reference recipe ↗"}
    </a>
  </aside>;
}
