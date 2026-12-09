import { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import { UserRound } from "lucide-react";
import { cn } from "@/lib/utils";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";

export const OBSERVER_API = "/api/observer";
const Session = createContext(null);
const input = "mt-1 block w-full rounded-md border border-slate-500 bg-slate-950 px-3 py-2 text-slate-100";
const button = "rounded-md bg-cyan-300 px-3 py-2 text-sm font-semibold text-slate-950 hover:bg-cyan-200 disabled:opacity-50";
const secondary = "rounded-md border border-slate-500 bg-slate-950/80 px-3 py-2 text-sm text-white hover:border-cyan-300";

export async function observerRequest(path, method = "GET", body) {
  const upload = body instanceof Blob;
  const response = await fetch(OBSERVER_API + path, {
    method,
    credentials: "same-origin",
    ...(body ? { headers: { "Content-Type": upload ? "application/octet-stream" : "application/json" },
      body: upload ? body : JSON.stringify(body) } : {})
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = result.detail;
    const message = typeof detail === "string" ? detail :
      Array.isArray(detail) ? "请检查必填字段或字段长度。" : "暂时无法完成请求";
    const error = new Error(message);
    error.status = response.status;
    throw error;
  }
  return result;
}

function Avatar({ user, size = "h-8 w-8" }) {
  const base = size + " shrink-0 rounded-full";
  return user.avatar
    ? <img alt="" className={base + " object-cover"} src={user.avatar} />
    : <span aria-hidden className={base + " grid place-items-center bg-cyan-900 text-cyan-100"}><UserRound size={17} /></span>;
}

export function ObserverSessionProvider({ children }) {
  const [user, setUser] = useState(undefined);
  const [dialog, setDialog] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const continuation = useRef(null);
  const sessionRevision = useRef(0);

  useEffect(() => {
    let active = true;
    const revision = sessionRevision.current;
    observerRequest("/session").then((value) => {
      if (active && sessionRevision.current === revision) setUser(value);
    }).catch(() => {
      if (active && sessionRevision.current === revision) setUser(null);
    });
    return () => { active = false; };
  }, []);

  function show(mode, onSuccess = null) {
    continuation.current = onSuccess;
    setError("");
    setDialog(mode);
  }

  function requireLogin(onSuccess) {
    if (user) onSuccess();
    else show("login", onSuccess);
  }

  function close() {
    if (busy) return;
    continuation.current = null;
    setDialog(null);
    setError("");
  }

  const clearSession = useCallback(() => {
    sessionRevision.current++;
    setUser(null);
    setDialog(null);
  }, []);

  async function perform(run) {
    setBusy(true);
    setError("");
    try { await run(); } catch (err) { setError(err.message); }
    finally { setBusy(false); }
  }

  function authenticate(event) {
    event.preventDefault();
    const form = Object.fromEntries(new FormData(event.currentTarget));
    const register = dialog === "register";
    if (!register && form.phone.includes("@")) {
      form.email = form.phone;
      form.phone = "";
    }
    perform(async () => {
      const result = await observerRequest("/session?register=" + register, "POST", form);
      sessionRevision.current++;
      setUser(result);
      setDialog(null);
      const resume = continuation.current;
      continuation.current = null;
      if (resume) resume();
    });
  }

  const register = dialog === "register";
  return <Session.Provider value={{ user, show, requireLogin, clearSession }}>
    {children}
    <Dialog open={Boolean(dialog)} onOpenChange={(open) => { if (!open) close(); }}>
      <DialogContent className="max-h-[90dvh] max-w-md overflow-y-auto border-slate-700 bg-slate-900 text-slate-100">
        <DialogHeader className={dialog === "profile" ? undefined : "text-center sm:text-center"}>
          <DialogTitle>{dialog === "profile" ? "个人资料" : register ? "注册" : "登录"}</DialogTitle>
          <DialogDescription className="sr-only">
            {dialog === "profile" ? "更换个人头像或退出登录" : "登录或注册以添加观摩账号"}
          </DialogDescription>
        </DialogHeader>
        {dialog === "profile" && user ? <div className="space-y-4">
          <div className="flex items-center gap-3"><Avatar user={user} size="h-12 w-12" /><strong>{user.nickname}</strong></div>
          <label className="block text-sm">更换头像
            <input type="file" className={input} accept="image/png,image/jpeg,image/webp" disabled={busy} onChange={(event) => {
              const file = event.currentTarget.files?.[0];
              if (!file) return;
              event.currentTarget.value = "";
              perform(async () => {
                const result = await observerRequest("/avatar", "PUT", file);
                setUser((current) => current ? { ...current, avatar: result.avatar } : current);
              });
            }} />
          </label>
          <button className={secondary} type="button" disabled={busy}
            onClick={() => perform(async () => { await observerRequest("/session", "DELETE"); clearSession(); })}>退出登录</button>
        </div> : <form className={"space-y-3 text-sm " + (register ? "" : "mx-auto w-full max-w-xs text-center")} key={dialog} onSubmit={authenticate}>
          <label className="block">手机号{register && <span className="ml-1 text-red-400" aria-hidden="true">*</span>}
            <input className={input + (register ? "" : " text-center")} name="phone" autoComplete="username" inputMode={register ? "tel" : undefined}
              type={register ? "tel" : "text"} maxLength={register ? 36 : 254} required />
          </label>
          {register && <label className="block">昵称<span className="ml-1 text-red-400" aria-hidden="true">*</span>
            <input className={input} name="nickname" autoComplete="nickname" maxLength={28} required />
          </label>}
          <label className="block">密码{register && <span className="ml-1 text-red-400" aria-hidden="true">*</span>}
            <input className={input + (register ? "" : " text-center")} name="password" type="password" autoComplete={register ? "new-password" : "current-password"}
              minLength={12} maxLength={128} required />
            {register && <small className="text-slate-300">至少 12 个字符</small>}
          </label>
          {register && <>
            <label className="block">邮箱（选填）<input className={input} type="email" name="email" autoComplete="email" maxLength={254} /></label>
            <label className="block">微信（选填）<input className={input} name="wechat" maxLength={64} /></label>
            <label className="block">QQ（选填）<input className={input} name="qq" maxLength={32} /></label>
          </>}
          <div className="flex flex-col items-center gap-3 pt-2">
            <button className={button} disabled={busy}>{register ? "注册并登录" : "登录"}</button>
            <button className="text-cyan-200 underline" type="button" disabled={busy} onClick={() => {
              setError(""); setDialog(register ? "login" : "register");
            }}>{register ? "已有账号" : "注册账号"}</button>
          </div>
        </form>}
        {error && <p role="alert" className={"text-sm text-red-300 " + (dialog === "login" ? "text-center" : "")}>{error}</p>}
      </DialogContent>
    </Dialog>
  </Session.Provider>;
}

export function useObserverSession() {
  return useContext(Session);
}

export function ObserverUserControls({ compact = false }) {
  const session = useObserverSession();
  if (!session || session.user === undefined) return null;
  const { user, show } = session;
  if (user) return <button type="button" className={cn(
    "flex max-w-40 items-center gap-2 rounded-full border border-cyan-700 bg-slate-950/90 px-2 py-1 text-sm text-white",
    compact && "min-h-6 max-w-28 gap-1 px-1.5 py-0 text-xs"
  )} aria-label={user.nickname + "的个人资料"} onClick={() => show("profile")}>
    <Avatar user={user} size={compact ? "h-5 w-5" : undefined} /><span className="truncate pr-1">{user.nickname}</span>
  </button>;
  const size = compact ? "min-h-6 flex-1 whitespace-nowrap px-2 py-0 text-xs" : undefined;
  return <div className={cn("flex items-center gap-2", compact && "gap-1")}>
    <button type="button" className={cn(secondary, size)} onClick={() => show("register")}>注册</button>
    <button type="button" className={cn(button, size)} onClick={() => show("login")}>登录</button>
  </div>;
}
