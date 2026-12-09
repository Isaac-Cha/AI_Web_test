import "@/App.css";
import { BrowserRouter, Routes, Route, Navigate } from "react-router-dom";
import { LanguageProvider } from "@/context/LanguageContext";
import { ObserverSessionProvider } from "@/context/ObserverSession";
import Home from "@/pages/Home";
import Observer from "@/pages/Observer";
import Apple from "@/pages/Apple";
import Hybrid from "@/pages/Hybrid";
import EADetail from "@/pages/EADetail";
import IndicatorDetail from "@/pages/IndicatorDetail";
import EAList from "@/pages/EAList";
import IndicatorsList from "@/pages/IndicatorsList";
import TutorialsList from "@/pages/TutorialsList";
import ArticleList from "@/pages/ArticleList";
import ArticleDetail from "@/pages/ArticleDetail";

// Admin
import AdminLayout from "@/admin/AdminLayout";
import Login from "@/admin/Login";
import Dashboard from "@/admin/Dashboard";
import SubmissionsManager from "@/admin/SubmissionsManager";
import IndicatorManager from "@/admin/IndicatorManager";
import TutorialManager from "@/admin/TutorialManager";
import ArticleManager from "@/admin/ArticleManager";
import { ObserverAdminList, ObserverAdminDetail, ObserverProbeAdmin } from "@/admin/ObserverManager";

import { Toaster } from "@/components/ui/sonner";
import CustomCursor from "@/components/CustomCursor";
import MouseTrail from "@/components/MouseTrail";
import FloatingWechat from "@/components/FloatingWechat";

function App() {
  return (
    <LanguageProvider>
      <div className="App min-h-screen">
        <ObserverSessionProvider>
        <BrowserRouter>
          <MouseTrail />
          <CustomCursor />
          <Routes>
            {/* Admin */}
            <Route path="/admin/login" element={<Login />} />
            <Route path="/admin" element={<AdminLayout />}>
              <Route index element={<Dashboard />} />
              <Route path="submissions" element={<SubmissionsManager />} />
              <Route path="eas" element={<Navigate to="/admin/observer" replace />} />
              <Route path="indicators" element={<IndicatorManager />} />
              <Route path="tutorials" element={<TutorialManager />} />
              <Route path="articles" element={<ArticleManager />} />
              <Route path="observer" element={<ObserverAdminList />} />
              <Route path="observer/:account" element={<ObserverAdminDetail />} />
              <Route path="observer/probes" element={<ObserverProbeAdmin />} />
            </Route>

            {/* Sci-Fi (default) */}
            <Route path="/" element={<Home />} />
            <Route path="/observer" element={<Observer />} />
            <Route path="/ea" element={<EAList />} />
            <Route path="/ea/:id" element={<EADetail />} />
            <Route path="/indicators" element={<IndicatorsList />} />
            <Route path="/indicator/:id" element={<IndicatorDetail />} />
            <Route path="/tutorials" element={<TutorialsList />} />
            <Route path="/articles" element={<ArticleList />} />
            <Route path="/articles/:slug" element={<ArticleDetail />} />

            {/* Apple */}
            <Route path="/apple" element={<Apple />} />
            <Route path="/apple/ea" element={<EAList />} />
            <Route path="/apple/ea/:id" element={<EADetail />} />
            <Route path="/apple/indicators" element={<IndicatorsList />} />
            <Route path="/apple/indicator/:id" element={<IndicatorDetail />} />
            <Route path="/apple/tutorials" element={<TutorialsList />} />
            <Route path="/apple/articles" element={<ArticleList />} />
            <Route path="/apple/articles/:slug" element={<ArticleDetail />} />

            {/* Hybrid */}
            <Route path="/hybrid" element={<Hybrid />} />
            <Route path="/hybrid/ea" element={<EAList />} />
            <Route path="/hybrid/ea/:id" element={<EADetail />} />
            <Route path="/hybrid/indicators" element={<IndicatorsList />} />
            <Route path="/hybrid/indicator/:id" element={<IndicatorDetail />} />
            <Route path="/hybrid/tutorials" element={<TutorialsList />} />
            <Route path="/hybrid/articles" element={<ArticleList />} />
            <Route path="/hybrid/articles/:slug" element={<ArticleDetail />} />
          </Routes>
          <FloatingWechat />
          <Toaster position="top-center" theme="dark" />
        </BrowserRouter>
        </ObserverSessionProvider>
      </div>
    </LanguageProvider>
  );
}

export default App;
