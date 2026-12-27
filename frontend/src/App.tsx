import React from "react";
import { Navigate, Route, Routes } from "react-router-dom";
import { Shell } from "@/components/layout/Shell";
import { Dashboard } from "@/pages/Dashboard";
import { Books } from "@/pages/Books";
import { Upload } from "@/pages/Upload";
import { BookDetail } from "@/pages/BookDetail";
import { Queue } from "@/pages/Queue";
import { PatchesPage } from "@/pages/PatchesPage";
import { KagglePackagesPage } from "@/pages/KagglePackagesPage";
import { Video } from "@/pages/Video";
import { MediaPage } from "@/pages/MediaPage";
import { MediaBrowserPage } from "@/pages/MediaBrowserPage";
import { MusicPage } from "@/pages/MusicPage";
import { PhotosPage } from "@/pages/PhotosPage";
import { VoicesPage } from "@/pages/VoicesPage";
import { SocialsPage } from "@/pages/socials/SocialsPage";
import { DrivePage } from "@/pages/DrivePage";
import { NetworkPage } from "@/pages/NetworkPage";
import { PlatformPage } from "@/pages/PlatformPage";
import { DatabaseIoPage } from "@/pages/DatabaseIoPage";
import { LogsPage } from "@/pages/LogsPage";
import { EffectsPage } from "@/pages/EffectsPage";
import { ProductionSettingsPage } from "@/pages/ProductionSettingsPage";
import { GameplayPage } from "@/pages/GameplayPage";
import { TtsModelsPage } from "@/pages/TtsModelsPage";
import { OverlayTemplatesPage } from "@/pages/overlay-templates/OverlayTemplatesPage";
import { OverlayTemplateEditor } from "@/pages/overlay-templates/OverlayTemplateEditor";
import { NotFound } from "@/pages/NotFound";
import { ToastViewport } from "@/components/ui/toast";
import { ConfirmDialogHost } from "@/components/ui/confirm";

function App() {
  return (
    <Shell>
      <ToastViewport />
      <ConfirmDialogHost />
      <Routes>
        <Route path="/" element={<Dashboard />} />
        <Route path="/books" element={<Books />} />
        <Route path="/books/upload" element={<Upload />} />
        <Route path="/upload" element={<Upload />} />
        <Route path="/books/:id/*" element={<BookDetail />} />
        <Route path="/queue" element={<Queue />} />
        <Route path="/patches" element={<PatchesPage />} />
        <Route path="/kaggle" element={<KagglePackagesPage />} />
        <Route path="/video" element={<Video />} />
        <Route path="/music" element={<MusicPage />} />
        <Route path="/photos" element={<PhotosPage />} />
        <Route path="/voices" element={<VoicesPage />} />
        <Route path="/media" element={<MediaPage />} />
        <Route path="/media-browser" element={<MediaBrowserPage />} />
        <Route path="/socials/*" element={<SocialsPage />} />
        {/* Đường dẫn cũ của trang YouTube (bookmark, link trong tài liệu). */}
        <Route path="/youtube" element={<Navigate to="/socials/youtube" replace />} />
        <Route path="/drive" element={<DrivePage />} />
        <Route path="/network" element={<NetworkPage />} />
        <Route path="/platform" element={<PlatformPage />} />
        <Route path="/database-io" element={<DatabaseIoPage />} />
        <Route path="/logs" element={<LogsPage />} />
        <Route path="/effects" element={<EffectsPage />} />
        <Route path="/production-defaults" element={<ProductionSettingsPage />} />
        <Route path="/gameplay" element={<GameplayPage />} />
        <Route path="/tts-models" element={<TtsModelsPage />} />
        <Route path="/overlay-templates" element={<OverlayTemplatesPage />} />
        <Route path="/overlay-templates/new" element={<OverlayTemplateEditor />} />
        <Route path="/overlay-templates/:id" element={<OverlayTemplateEditor />} />
        <Route path="*" element={<NotFound />} />
      </Routes>
    </Shell>
  );
}

export default App;
