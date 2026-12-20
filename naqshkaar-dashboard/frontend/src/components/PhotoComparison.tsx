// The model beside its photo, seen from where the photo was taken, and the correction of its colours when one is offered.
// It informs: nothing here approves a model, and nothing changes before a person pressed the button.
import { Badge, Button, Group, Paper, Stack, Text } from "@mantine/core";

import { labToCss } from "../format";
import type { Asset, PaintArea } from "../types";

const LOW = 0.8; // as photo_match_warn on the server

function Swatch({ lab, label }: { lab: PaintArea["paint"]; label: string }) {
  return <span className="swatch" role="img" aria-label={label} title={label} style={{ background: labToCss(lab) }} />;
}

export default function PhotoComparison({ asset, busy, onUse }: { asset: Asset; busy: boolean; onUse: (use: boolean) => void }) {
  const match = asset.photo_match;
  if (!match || !asset.photo_picture_url) return null;
  const changed = match.areas.filter((a) => a.shift && a.photo);
  const open = asset.status === "in_review" || asset.status === "needs_correction";
  const labels = ["Photo", asset.paint ? "As generated" : "Model", ...(match.pictures === 3 ? [asset.paint ? "Corrected (in use)" : "Corrected"] : [])];
  return (
    <Paper withBorder p="xs">
      <Stack gap="xs">
        <Group gap="xs">
          <Text size="sm" fw={600}>From the photo's angle</Text>
          <Badge variant="light" color={match.overlap < LOW || match.elsewhere !== null ? "orange" : "teal"}>
            Looks like the photo: {Math.round(match.overlap * 100)}%
          </Badge>
        </Group>
        <div>
          <img className="photo-strip" src={asset.photo_picture_url} alt={`${labels.join(", ")}, side by side`} />
          <div className="strip-labels" style={{ gridTemplateColumns: `repeat(${labels.length}, 1fr)` }}>
            {labels.map((l) => <Text key={l} size="xs" ta="center">{l}</Text>)}
          </div>
        </div>
        {changed.length > 0 && (match.offered || asset.paint) && (
          <>
            <Group gap="md">
              {changed.map((a, i) => (
                <Group key={i} gap={4}>
                  <Swatch lab={a.paint} label="The model's colour" />
                  <Text size="xs" aria-hidden>to</Text>
                  <Swatch lab={[0, 1, 2].map((n) => a.paint[n] + a.shift![n]) as PaintArea["paint"]} label="Corrected colour" />
                  <Text size="xs" c="dimmed">{Math.round(a.share * 100)}% of it{a.limited && ", as far as is allowed"}</Text>
                </Group>
              ))}
            </Group>
            {open && (
              <Group gap="xs">
                {asset.paint ? (
                  <Button size="xs" variant="default" loading={busy} onClick={() => onUse(false)}>Back to the generated colours</Button>
                ) : (
                  <Button size="xs" loading={busy} onClick={() => onUse(true)}>Use the corrected colours</Button>
                )}
                <Text size="xs" c="dimmed">The photo and the generated file stay as they are. It is checked again afterwards.</Text>
              </Group>
            )}
          </>
        )}
      </Stack>
    </Paper>
  );
}
