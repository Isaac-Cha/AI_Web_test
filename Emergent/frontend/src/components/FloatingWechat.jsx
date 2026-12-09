import React, { useEffect, useState } from "react";
import { MessageCircle, X } from "lucide-react";
import { useLocation } from "react-router-dom";

export default function FloatingWechat() {
  const [open, setOpen] = useState(true);
  const { pathname } = useLocation();
  const isObserver = pathname.startsWith("/observer");
  const isAdmin = pathname === "/admin" || pathname.startsWith("/admin/");
  useEffect(() => setOpen(true), [isObserver]);
  useEffect(() => {
    const handler = () => setOpen(true);
    window.addEventListener("open-wechat-panel", handler);
    return () => window.removeEventListener("open-wechat-panel", handler);
  }, []);
  if (isAdmin) return null;

  return (
    <div className="fixed bottom-3 right-3 sm:bottom-6 sm:right-6 z-40 flex flex-col items-end gap-3" data-testid="floating-wechat">
      {open && (
        <div
          className="glass-strong rounded-2xl p-2.5 w-40 sm:p-4 sm:w-60 border-cyan2/40 shadow-[0_20px_60px_-10px_rgba(0,240,255,0.25)] animate-fade-up"
          id="wechat-qr-panel"
          data-testid="wechat-qr-panel"
        >
          <div className="flex items-center justify-between mb-3">
            <div>
              <div className="section-label">WeChat</div>
              <div className="text-white text-sm font-semibold">扫码添加顾问</div>
            </div>
            <button
              onClick={() => setOpen(false)}
              className="text-gray-400 hover:text-white"
              aria-label="关闭微信二维码"
              data-testid="close-wechat-panel"
            >
              <X size={16} />
            </button>
          </div>
          <div className="aspect-square rounded-xl bg-white p-3 flex items-center justify-center">
            <img
              src="/img/wechat-qr.png"
              alt="微信联系二维码"
              className="w-full h-full object-contain"
              onError={(e) => { e.currentTarget.style.display = "none"; }}
            />
          </div>
        </div>
      )}
      <button
        onClick={() => setOpen((v) => !v)}
        data-testid="toggle-wechat-button"
        className="relative w-11 h-11 sm:w-14 sm:h-14 rounded-full bg-gradient-to-br from-cyan2 to-[#0EA5E9] text-black flex items-center justify-center shadow-[0_10px_40px_-10px_rgba(0,240,255,0.6)] hover:scale-105 transition-transform pulse-ring"
        aria-label="微信联系"
        aria-controls="wechat-qr-panel"
        aria-expanded={open}
      >
        <MessageCircle size={22} />
      </button>
    </div>
  );
}
