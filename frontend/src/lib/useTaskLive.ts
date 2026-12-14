// A task's live state: WebSocket push (every frame has GET /tasks/{id}'s shape),
// falling back to polling every 2s if the socket cannot open or closes early.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { getTask, taskStreamSocket } from "@/api/endpoints";
import { TERMINAL, type TaskState } from "@/api/types";

export type Transport = "connecting" | "live" | "polling" | "done";

export function useTaskLive(taskId: string | undefined) {
  const qc = useQueryClient();
  const [transport, setTransport] = useState<Transport>("connecting");
  const pollRef = useRef(false);

  const query = useQuery({
    queryKey: ["task", taskId],
    queryFn: () => getTask(taskId!),
    enabled: Boolean(taskId),
    refetchInterval: (q) => {
      const s = q.state.data?.status;
      if (s && TERMINAL.includes(s)) return false;
      return pollRef.current ? 2000 : false;
    },
  });

  useEffect(() => {
    if (!taskId) return;
    let closedByUs = false;
    let gotTerminal = false;
    let ws: WebSocket;
    try {
      ws = taskStreamSocket(taskId);
    } catch {
      pollRef.current = true;
      setTransport("polling");
      return;
    }
    ws.onopen = () => setTransport("live");
    ws.onmessage = (ev) => {
      try {
        // A frame carries the live fields only (status, checklist, pending
        // input, result); merge it so the request text, mode and ledger stay.
        const frame = JSON.parse(ev.data) as Partial<TaskState>;
        qc.setQueryData<TaskState>(["task", taskId], (prev) => ({ ...(prev ?? {}), ...frame }) as TaskState);
        if (frame.status && TERMINAL.includes(frame.status)) {
          gotTerminal = true;
          setTransport("done");
          qc.invalidateQueries({ queryKey: ["task", taskId] }); // the full state, ledger included
          qc.invalidateQueries({ queryKey: ["tasks"] });
        }
      } catch {
        /* ignore malformed frames */
      }
    };
    const fallBack = () => {
      if (closedByUs || gotTerminal) return;
      pollRef.current = true;
      setTransport("polling");
      qc.invalidateQueries({ queryKey: ["task", taskId] });
    };
    ws.onerror = fallBack;
    ws.onclose = fallBack;
    return () => {
      closedByUs = true;
      pollRef.current = false;
      ws.close();
    };
  }, [taskId, qc]);

  return { ...query, transport };
}
