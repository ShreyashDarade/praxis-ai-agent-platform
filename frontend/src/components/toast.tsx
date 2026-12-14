import { CheckCircle2, X, XCircle } from "lucide-react";
import { createContext, type ReactNode, useCallback, useContext, useRef, useState } from "react";

interface ToastItem { id: number; tone: "ok" | "bad"; title: string; detail?: string }
const ToastCtx = createContext<(t: Omit<ToastItem, "id">) => void>(() => {});

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([]);
  const timers = useRef(new Map<number, ReturnType<typeof setTimeout>>());
  const remove = useCallback((id: number) => {
    setItems((all) => all.filter((t) => t.id !== id));
    clearTimeout(timers.current.get(id));
    timers.current.delete(id);
  }, []);
  const schedule = useCallback((id: number) => {
    timers.current.set(id, setTimeout(() => remove(id), 5000));
  }, [remove]);
  const push = useCallback((t: Omit<ToastItem, "id">) => {
    const id = Date.now() + Math.random();
    setItems((all) => [...all.slice(-3), { ...t, id }]);
    schedule(id);
  }, [schedule]);
  return (
    <ToastCtx.Provider value={push}>
      {children}
      <div className="toasts" role="region" aria-label="Notifications" aria-live="polite">
        {items.map((t) => (
          <div
            key={t.id}
            className={`toast ${t.tone}`}
            onMouseEnter={() => clearTimeout(timers.current.get(t.id))}
            onMouseLeave={() => schedule(t.id)}
          >
            {t.tone === "ok" ? <CheckCircle2 aria-hidden /> : <XCircle aria-hidden />}
            <div className="grow">
              <strong>{t.title}</strong>
              {t.detail && <span className="muted">{t.detail}</span>}
            </div>
            <button className="btn btn-quiet btn-sm btn-icon" aria-label="Dismiss" onClick={() => remove(t.id)}><X size={14} aria-hidden /></button>
          </div>
        ))}
      </div>
    </ToastCtx.Provider>
  );
}

export const useToast = () => useContext(ToastCtx);
