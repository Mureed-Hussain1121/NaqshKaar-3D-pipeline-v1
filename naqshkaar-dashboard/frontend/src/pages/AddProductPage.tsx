// A product no scraper brings: every detail by hand, its pictures, and a 3D model when there is one.
import { Alert, Anchor, Button, FileInput, Group, Stack, Text, Title } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";

import { api, ApiError } from "../api";
import ProductForm, { EMPTY, type Draft } from "../components/ProductForm";
import { IconAlertTriangle, IconPhoto, IconUpload } from "../icons";
import { useRefresh } from "../work";

export default function AddProductPage() {
  const navigate = useNavigate();
  const refresh = useRefresh();
  const [draft, setDraft] = useState<Draft>(EMPTY);
  const [pictures, setPictures] = useState<File[]>([]);
  const [model, setModel] = useState<File | null>(null);
  const [wrong, setWrong] = useState<{ field: string; message: string } | null>(null);
  const [saving, setSaving] = useState<string | null>(null);

  const save = async () => {
    setWrong(null);
    setSaving("Saving…");
    let id: number;
    try {
      const { width, depth, height, components, ...rest } = draft;
      ({ id } = await api.addProduct({ ...rest, size: { width, depth, height }, components: components.length ? components : undefined }));
    } catch (e) {
      const error = e as ApiError;
      setWrong({ field: error.field ?? "", message: error.message });
      setSaving(null);
      return;
    }
    // the product is there now: a file that is refused is said, and can be brought again on its page
    for (const [n, file] of pictures.entries()) {
      setSaving(`Picture ${n + 1} of ${pictures.length}…`);
      await api.uploadPicture(id, file).catch((e: Error) => notifications.show({ color: "red", title: file.name, message: e.message, autoClose: 12000 }));
    }
    if (model) {
      setSaving("The 3D model…");
      await api.uploadModel(id, model).catch((e: Error) => notifications.show({ color: "red", title: model.name, message: e.message, autoClose: 12000 }));
    }
    refresh();
    navigate(`/products/${id}`);
  };

  return (
    <Stack gap="md" maw={820}>
      <div>
        <Anchor component={Link} to="/products" size="sm">Products</Anchor>
        <Title order={2}>Add a product</Title>
      </div>
      <ProductForm draft={draft} onChange={setDraft} wrong={wrong} />
      <FileInput label="Pictures" description="The first one is the main picture. JPG, PNG or WebP, at most 25 MB each." multiple clearable value={pictures}
        onChange={setPictures} accept="image/jpeg,image/png,image/webp" leftSection={<IconPhoto size={16} aria-hidden />} placeholder="Choose pictures" />
      <FileInput label="3D model (optional)" description="A GLB file, at most 200 MB. It is fitted to the size above and waits in Review." clearable value={model} onChange={setModel}
        accept=".glb,model/gltf-binary" leftSection={<IconUpload size={16} aria-hidden />} placeholder="Choose a GLB file" />
      {wrong && !["title", "price", "size", "category", "retailer", "product_url", "components", "color", "material", "description"].includes(wrong.field) && (
        <Alert color="red" icon={<IconAlertTriangle aria-hidden />}>{wrong.message}</Alert>
      )}
      <Group justify="flex-end">
        {wrong && <Text size="sm" c="red">Something is not right yet: see above.</Text>}
        <Button variant="default" component={Link} to="/products">Cancel</Button>
        <Button onClick={() => void save()} loading={!!saving}>Add it</Button>
      </Group>
      {saving && <Text size="sm" c="dimmed" ta="end" aria-live="polite">{saving}</Text>}
    </Stack>
  );
}
