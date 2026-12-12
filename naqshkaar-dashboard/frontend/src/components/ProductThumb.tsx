import { Center } from "@mantine/core";
import { IconPhoto } from "../icons";
import { useState } from "react";

import { sizedImage } from "../format";

/** A store picture, loaded at the size it is shown (2x for sharp screens), with a calm fallback. */
export default function ProductThumb({ url, size, alt }: { url: string | null; size: number; alt: string }) {
  const [broken, setBroken] = useState(false);
  if (!url || broken) {
    return (
      <Center w={size} h={size} className="thumb" aria-label={`${alt}: no picture`}>
        <IconPhoto size={size * 0.4} stroke={1.3} color="var(--mantine-color-dimmed)" aria-hidden />
      </Center>
    );
  }
  return (
    <img
      src={sizedImage(url, size * 2) ?? undefined}
      alt={alt}
      width={size}
      height={size}
      loading="lazy"
      referrerPolicy="no-referrer"
      className="thumb"
      onError={() => setBroken(true)}
    />
  );
}
