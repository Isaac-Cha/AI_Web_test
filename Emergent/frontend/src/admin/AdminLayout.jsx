import React, { useEffect, useState } from "react";
import { Outlet, useNavigate, Link, useLocation } from "react-router-dom";
import { MessageSquare, LayoutDashboard, BarChart2, BookOpen, FileText, ListChecks, LogOut } from "lucide-react";
import { toast } from "sonner";
import api from "./api";

export default function AdminLayout() {
  const navigate = useNavigate();
  const location = useLocation();
  const [checkingAuth, setCheckingAuth] = useState(true);

  useEffect(() => {
    const token = localStorage.getItem("admin_token");
    if (!token) {
      navigate("/admin/login");
      return;
    }

    api
      .get("/submissions?limit=1")
      .then(() => setCheckingAuth(false))
      .catch((error) => {
        if (error.response?.status !== 401) {
          toast.error("管理员身份验证失败，请检查后台服务");
          setCheckingAuth(false);
        }
      });
  }, [navigate]);

  const handleLogout = () => {
    localStorage.removeItem("admin_token");
    toast.success("已登出");
    navigate("/admin/login");
  };

  const navItems = [
    { path: "/admin", icon: <LayoutDashboard size={20} />, label: "总览 (Overview)" },
    { path: "/admin/submissions", icon: <MessageSquare size={20} />, label: "留言与申请" },
    { path: "/admin/observer", icon: <ListChecks size={20} />, label: "观摩列表" },
    { path: "/admin/indicators", icon: <BarChart2 size={20} />, label: "指标管理" },
    { path: "/admin/tutorials", icon: <BookOpen size={20} />, label: "教程管理" },
    { path: "/admin/articles", icon: <FileText size={20} />, label: "文章与研究" },
  ];

  const currentPage = navItems.find((item) => item.path === location.pathname ||
    (item.path !== "/admin" && location.pathname.startsWith(item.path + "/")));

  if (checkingAuth) {
    return (
      <div className="min-h-screen bg-neutral-900 flex items-center justify-center text-neutral-400">
        正在验证管理员身份...
      </div>
    );
  }

  return (
    <div className="flex h-screen bg-neutral-900 text-white font-sans">
      {/* Sidebar */}
      <div className="w-64 bg-neutral-950 border-r border-neutral-800 flex flex-col">
        <div className="h-16 flex items-center px-6 border-b border-neutral-800">
          <span className="text-lg font-bold text-blue-400">Emergent Admin</span>
        </div>
        <div className="flex-1 py-6 px-4 space-y-2 overflow-y-auto">
          {navItems.map((item) => {
            const isActive = currentPage?.path === item.path;
            return (
              <Link
                key={item.path}
                to={item.path}
                className={`flex items-center gap-3 px-4 py-3 rounded-xl transition-colors ${
                  isActive
                    ? "bg-blue-500/10 text-blue-400"
                    : "text-neutral-400 hover:bg-neutral-800 hover:text-white"
                }`}
              >
                {item.icon}
                <span className="font-medium">{item.label}</span>
              </Link>
            );
          })}
        </div>
        <div className="p-4 border-t border-neutral-800">
          <button
            onClick={handleLogout}
            className="flex items-center gap-3 px-4 py-3 w-full rounded-xl text-neutral-400 hover:bg-red-500/10 hover:text-red-400 transition-colors"
          >
            <LogOut size={20} />
            <span className="font-medium">退出登录</span>
          </button>
        </div>
      </div>

      {/* Main Content */}
      <div className="flex-1 flex flex-col min-w-0 overflow-hidden">
        <header className="h-16 bg-neutral-900 border-b border-neutral-800 flex items-center px-8 shadow-sm">
          <h2 className="text-xl font-semibold text-white">
            {currentPage?.label || "管理控制台"}
          </h2>
        </header>
        <main className="flex-1 overflow-y-auto p-8 bg-neutral-900">
          <div className="max-w-6xl mx-auto">
            <Outlet />
          </div>
        </main>
      </div>
    </div>
  );
}
