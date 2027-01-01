"use client";

import { type FormEvent, useState } from "react";

import { Button, ButtonLink } from "@/components/button";
import { Card } from "@/components/ui/card";
import { Field, FormError, INPUT } from "@/components/ui/field";
import type { Tone } from "@/components/ui/tone";
import { api } from "@/lib/api/client";
import type { RunEvent, RunView } from "@/lib/runs/types";

type Ending = {
  tone: Tone;
  title: string;
  text: string;
  paused?: { revision: number }; // waiting for a plan decision
  questions?: string[]; // the reader's, for the author to answer
};

// Where a run stopped early, in words (backend/orchestrator/runner.py)
const FAILED: Record<string, string> = {
  timed_out: "The run took too long",
  interrupted: "The server restarted",
  redelivered: "The run kept stopping",
};

/** How the run ended, in plain words; null while it hasn't. */
export function endingOf(run: RunView, events: RunEvent[]): Ending | null {
  const end = events.findLast((e) => ["run_ended", "run_failed", "run_paused"].includes(e.kind));
  if (!end) return null;
  const outcome = String(end.data.outcome ?? "");
  const message = typeof end.data.message === "string" ? end.data.message : "";
  if (end.kind === "run_failed") {
    const error = String(end.data.error ?? "");
    return {
      tone: "rose",
      title: FAILED[error] ?? "The run failed",
      text: message || `Something went wrong on our side (${error}). Try the run again.`,
    };
  }
  if (end.kind === "run_paused")
    return {
      tone: "butter",
      title: "The plan is waiting for you",
      text: "Nothing is built until you answer. Approve it, ask for changes, or reject it.",
      paused: { revision: Number(end.data.revision) || 0 },
    };
  if (outcome === "ready_to_merge")
    return {
      tone: "mint",
      title: "Pull request ready",
      text: "Built, tested and approved by the reviewer. Review it and merge.",
    };
  if (outcome === "budget_used")
    return { tone: "rose", title: "The run stopped", text: message || "Its budget is used up." };
  if (outcome === "blocked") {
    const read = events.findLast((e) => e.kind === "node_finished" && Array.isArray(e.data.asked));
    const questions = ((read?.data.asked ?? []) as unknown[]).map(String);
    return run.demo
      ? {
          tone: "butter",
          title: "The agents need answers",
          text: "The ticket left these open. Start it again with the answers in it. This run didn't use a free run.",
          questions,
        }
      : {
          tone: "butter",
          title: "The agents need answers",
          text: "Questions are posted on the Jira ticket. Answer them there and run it again.",
          questions,
        };
  }
  if (outcome === "plan_rejected")
    return { tone: "plain", title: "Plan rejected", text: "Nothing was built." };
  return {
    tone: "butter",
    title: "A person needs to look",
    text: run.prUrl
      ? "The pull request says what's left. Review it there."
      : "The agents stopped before a pull request. The feed above says why.",
  };
}

/** How the run ended, and what to do next. Shown once the run stops. onDecided: a plan
 * decision was sent (the run carries on), with its job id. */
export function ResultCard({
  run,
  events,
  onDecided,
}: {
  run: RunView;
  events: RunEvent[];
  onDecided?: (jobId: string) => void;
}) {
  const ending = endingOf(run, events);
  if (!ending) return null;
  return (
    <Card as="aside" tone={ending.tone} aria-label="How the run ended" className="space-y-4">
      <div className="flex flex-wrap items-center gap-4">
        <header className="mr-auto">
          <h2 className="font-display text-xl">{ending.title}</h2>
          <p className="text-sm text-muted">{ending.text}</p>
        </header>
        {run.prUrl && (
          <ButtonLink href={run.prUrl} target="_blank" rel="noreferrer">
            Open the pull request ↗
          </ButtonLink>
        )}
        {run.links?.ticketUrl && (
          <ButtonLink href={run.links.ticketUrl} target="_blank" rel="noreferrer" variant="ghost">
            Jira ticket ↗
          </ButtonLink>
        )}
      </div>
      {ending.questions && ending.questions.length > 0 && (
        <Questions questions={ending.questions} retry={run.demo ? run.title : undefined} />
      )}
      {ending.paused && (
        <PlanDecision run={run} revision={ending.paused.revision} onDecided={onDecided} />
      )}
    </Card>
  );
}

function Questions({ questions, retry }: { questions: string[]; retry?: string }) {
  return (
    <section aria-label="The reader's questions" className="space-y-3">
      <ol className="list-decimal space-y-1 pl-5 text-sm">
        {questions.map((question) => (
          <li key={question}>{question}</li>
        ))}
      </ol>
      {retry !== undefined && (
        <ButtonLink href={`/runs?title=${encodeURIComponent(retry)}`} size="sm">
          Edit and try again
        </ButtonLink>
      )}
    </section>
  );
}

type Decision = "approve" | "revise" | "reject";

/** Approve, revise (with what to change) or reject the plan waiting on this run. */
function PlanDecision({
  run,
  revision,
  onDecided,
}: {
  run: RunView;
  revision: number;
  onDecided?: (jobId: string) => void;
}) {
  const [feedback, setFeedback] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");

  async function decide(decision: Decision) {
    setPending(true);
    setError("");
    const { data, response } = await api
      .POST("/runs/{ticket}/plan-decision", {
        params: { path: { ticket: run.ticket }, query: { project_id: run.projectId } },
        body: { decision, feedback: decision === "revise" ? feedback.trim() : "", revision },
      })
      .catch(() => ({ data: undefined, response: undefined }));
    setPending(false);
    if (data) onDecided?.(data.job_id);
    else
      setError(
        response?.status === 404
          ? "This plan isn't waiting any more. Refresh the page."
          : "Couldn't send your answer. Please try again.",
      );
  }

  function onRevise(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    decide("revise");
  }

  return (
    <form onSubmit={onRevise} className="space-y-3" aria-label="Answer the plan">
      <Field label="What should change? (for Revise)">
        <textarea
          value={feedback}
          onChange={(event) => setFeedback(event.target.value)}
          rows={3}
          maxLength={4000}
          placeholder="Reuse the existing Button component"
          className={`${INPUT} py-2.5`}
        />
      </Field>
      <FormError message={error} />
      <div className="flex flex-wrap gap-2">
        <Button type="button" disabled={pending} onClick={() => decide("approve")}>
          Approve and build
        </Button>
        <Button type="submit" variant="ghost" disabled={pending || !feedback.trim()}>
          Revise
        </Button>
        <Button type="button" variant="danger" disabled={pending} onClick={() => decide("reject")}>
          Reject
        </Button>
      </div>
    </form>
  );
}
