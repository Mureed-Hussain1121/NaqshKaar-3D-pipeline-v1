import { Button, FileButton } from "@mantine/core";

import { api } from "../api";
import { IconUpload } from "../icons";
import { useAct } from "../work";

/** A GLB a person has. It is fitted to the listed size, checked, and waits in Review. */
export default function UploadModel({ productId }: { productId: number }) {
  const act = useAct();
  return (
    <FileButton accept=".glb,model/gltf-binary" onChange={(file) => file && act.mutate({ run: () => api.uploadModel(productId, file), done: "Received. It is checked now, then it waits in Review." })}>
      {(props) => <Button {...props} size="xs" variant="default" loading={act.isPending} leftSection={<IconUpload size={14} aria-hidden />}>Bring a GLB</Button>}
    </FileButton>
  );
}
