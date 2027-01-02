"use client";

import {
  createContext,
  type Dispatch,
  type ReactNode,
  type SetStateAction,
  useContext,
  useEffect,
  useState,
} from "react";

import { api } from "@/lib/api/client";
import type { components } from "@/lib/api/schema";

export type Credits = components["schemas"]["Credits"];
export type OwnProjectState = components["schemas"]["OwnProject"];

type CreditsState = { credits: Credits | null; spendOne: () => void };
type ProjectState = {
  project: OwnProjectState | null;
  setProject: Dispatch<SetStateAction<OwnProjectState | null>>;
  failed: boolean;
};

const Account = createContext<{ credits: CreditsState; project: ProjectState } | null>(null);

/** One copy of the account's credits and own project for everything inside: each is
 * fetched once, and a run started in one place counts down everywhere. Without it, each
 * hook below fetches its own. */
export function AccountProvider({ children }: { children: ReactNode }) {
  const credits = useCreditsState(true);
  const project = useOwnProjectState(true);
  return <Account value={{ credits, project }}>{children}</Account>;
}

/** The account's free runs (left is null: no limit), and a way to count one as used. */
export function useCredits(): CreditsState {
  const shared = useContext(Account);
  const own = useCreditsState(shared === null);
  return shared?.credits ?? own;
}

/** The user's own Jira and GitHub, from the API. project is null while loading. */
export function useOwnProject(): ProjectState {
  const shared = useContext(Account);
  const own = useOwnProjectState(shared === null);
  return shared?.project ?? own;
}

function useCreditsState(enabled: boolean): CreditsState {
  const [credits, setCredits] = useState<Credits | null>(null);
  useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    api.GET("/me/credits").then(({ data }) => {
      if (data && !cancelled) setCredits(data);
    });
    return () => {
      cancelled = true;
    };
  }, [enabled]);
  const spendOne = () => setCredits((c) => (c?.left ? { ...c, left: c.left - 1 } : c));
  return { credits, spendOne };
}

function useOwnProjectState(enabled: boolean): ProjectState {
  const [project, setProject] = useState<OwnProjectState | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    api.GET("/me/project").then(({ data }) => {
      if (cancelled) return;
      if (data) setProject(data);
      else setFailed(true);
    });
    return () => {
      cancelled = true;
    };
  }, [enabled]);
  return { project, setProject, failed };
}
