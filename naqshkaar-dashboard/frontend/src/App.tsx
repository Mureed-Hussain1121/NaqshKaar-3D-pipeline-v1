import { Center, Loader } from "@mantine/core";
import { useQuery } from "@tanstack/react-query";
import { Navigate, Route, Routes } from "react-router-dom";

import { api, ApiError } from "./api";
import Shell from "./components/Shell";
import AddProductPage from "./pages/AddProductPage";
import GeneratePage from "./pages/GeneratePage";
import HomePage from "./pages/HomePage";
import JobsPage from "./pages/JobsPage";
import ProductPage from "./pages/ProductPage";
import ProductsPage from "./pages/ProductsPage";
import PublishPage from "./pages/PublishPage";
import ReviewPage from "./pages/ReviewPage";
import SettingsPage from "./pages/SettingsPage";
import SignInPage from "./pages/SignInPage";
import StoresPage from "./pages/StoresPage";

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
        <Route path="/" element={<Navigate to="/home" replace />} />
        <Route path="/home" element={<HomePage />} />
        <Route path="/flow" element={<Navigate to="/home" replace />} />
        <Route path="/review" element={<ReviewPage />} />
        <Route path="/review/:productId" element={<ReviewPage />} />
        <Route path="/products" element={<ProductsPage />} />
        <Route path="/products/new" element={<AddProductPage />} />
        <Route path="/products/:productId" element={<ProductPage />} />
        <Route path="/catalogue" element={<Navigate to="/products" replace />} />
        <Route path="/generate" element={<GeneratePage />} />
        <Route path="/generate/:productId" element={<GeneratePage />} />
        <Route path="/jobs" element={<JobsPage />} />
        <Route path="/publish" element={<PublishPage />} />
        <Route path="/stores" element={<StoresPage />} />
        <Route path="/settings" element={<SettingsPage />} />
        <Route path="*" element={<Navigate to="/home" replace />} />
      </Routes>
    </Shell>
  );
}
