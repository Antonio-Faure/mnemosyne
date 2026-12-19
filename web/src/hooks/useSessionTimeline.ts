import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";

import {
  compareEvents,
  fetchSession,
  fetchSessionEvents,
  orderEvents,
  sessionIsLive,
} from "../lib/api";
import type { ObsEvent, Session } from "../lib/types";
import { useSessionStream } from "./useSessionStream";

export interface SessionTimeline {
  session: Session | null;
  events: ObsEvent[];
  live: boolean;
  loading: boolean;
  error: boolean;
  refetch: () => void;
}

/** Read one session and keep its timeline open on the live stream. The
 *  observatory never writes: this hook is a reader, like the API it calls.
 *
 *  Cost guards: a finished session is fetched once (no polling), and the SSE
 *  tail is only opened while the session is actually live. Events are
 *  appended without re-sorting when they arrive in order. */
export function useSessionTimeline(sessionId: string | null): SessionTimeline {
  const sessionQuery = useQuery({
    queryKey: ["session", sessionId],
    queryFn: () => fetchSession(sessionId as string),
    enabled: Boolean(sessionId),
    // Poll only until the session ends; then stop for good.
    refetchInterval: (query) => {
      const session = query.state.data as Session | null | undefined;
      return session && !session.ended_at ? 4000 : false;
    },
    staleTime: 2000,
  });

  const eventsQuery = useQuery({
    queryKey: ["events", sessionId],
    queryFn: () => fetchSessionEvents(sessionId as string),
    enabled: Boolean(sessionId),
    staleTime: 5000,
  });

  const [events, setEvents] = useState<ObsEvent[]>([]);
  const [streamAfter, setStreamAfter] = useState(0);

  useEffect(() => {
    setEvents([]);
    setStreamAfter(0);
  }, [sessionId]);

  useEffect(() => {
    const data = eventsQuery.data;
    if (!data) {
      setEvents([]);
      setStreamAfter(0);
      return;
    }
    setEvents(data);
    const last = data[data.length - 1];
    setStreamAfter(last ? last.id : 0);
  }, [eventsQuery.data, sessionId]);

  const live = sessionIsLive(sessionQuery.data ?? null);
  const streamReady = live && !eventsQuery.isPending;

  useSessionStream(
    sessionId ?? "",
    streamAfter,
    (event) => {
      setEvents((previous) => {
        if (previous.some((item) => item.id === event.id)) return previous;
        const last = previous[previous.length - 1];
        // The stream is ordered: appending is O(1) in the common case.
        if (!last || compareEvents(last, event) <= 0) {
          return [...previous, event];
        }
        return orderEvents([...previous, event]);
      });
    },
    streamReady,
  );

  return {
    session: sessionQuery.data ?? null,
    events,
    live,
    loading: Boolean(sessionId) && eventsQuery.isPending,
    error: eventsQuery.isError,
    refetch: () => {
      void sessionQuery.refetch();
      void eventsQuery.refetch();
    },
  };
}
