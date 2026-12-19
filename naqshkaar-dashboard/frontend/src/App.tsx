import { Center, Loader } from "@mantine/core";
import { useQuery } from "@tanstack/react-query";
import { Navigate, Route, Routes } from "react-router-dom";

import { api, ApiError } from "./api";
import Shell from "./components/Shell";
import CataloguePage from "./pages/CataloguePage";
import FlowPage from "./pages/FlowPage";
import GeneratePage from "./pages/GeneratePage";
import JobsPage from "./pages/JobsPage";
import PublishPage from "./pages/PublishPage";
import ReviewPage from "./pages/ReviewPage";
import SignInPage from "./pages/SignInPage";

export default function App() {
  const session = useQuery({
    queryKey: ["session"],
    queryFn: async () => {
      try {
        const who = await api.whoAmI();
        return who.name ? { name: who.name } : null;
      } catch (e) {
        if (e instanceof ApiError && e.status === 401) return null;
        throw e;
      }
    },
    staleTime: 60_000,
  });

  if (session.isPending) {
    return (
      <Center h="100vh">
        <Loader aria-label="Loading" />
      </Center>
    );
  }
  if (!session.data) return <SignInPage error={session.error as Error | null} />;

  return (
    <Shell userName={session.data.name}>
      <Routes>
        <Route path="/" element={<Navigate to="/flow" replace />} />
        <Route path="/flow" element={<FlowPage />} />
        <Route path="/review" element={<ReviewPage />} />
        <Route path="/review/:productId" element={<ReviewPage />} />
        <Route path="/catalogue" element={<CataloguePage />} />
        <Route path="/generate" element={<GeneratePage />} />
        <Route path="/generate/:productId" element={<GeneratePage />} />
        <Route path="/jobs" element={<JobsPage />} />
        <Route path="/publish" element={<PublishPage />} />
        <Route path="*" element={<Navigate to="/catalogue" replace />} />
      </Routes>
    </Shell>
  );
}
