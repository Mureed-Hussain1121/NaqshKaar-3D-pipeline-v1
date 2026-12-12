import { Alert, Button, Center, Code, Paper, PasswordInput, Stack, Text, Title } from "@mantine/core";
import { IconAlertTriangle, IconCube, IconKey } from "../icons";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api } from "../api";

export default function SignInPage({ error }: { error: Error | null }) {
  const [key, setKey] = useState("");
  const queryClient = useQueryClient();
  const signIn = useMutation({
    mutationFn: () => api.signIn(key),
    onSuccess: (who) => queryClient.setQueryData(["session"], who),
  });

  return (
    <Center mih="100vh" p="md">
      <Paper withBorder shadow="sm" p="xl" w={460} radius="lg">
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (key.trim()) signIn.mutate();
          }}
        >
          <Stack>
            <Stack gap={4} align="center">
              <IconCube size={40} stroke={1.5} color="var(--mantine-primary-color-filled)" aria-hidden />
              <Title order={2}>Naqshkaar 3D Studio</Title>
              <Text c="dimmed" size="sm">Sign in with an admin key</Text>
            </Stack>
            {error && (
              <Alert color="red" icon={<IconAlertTriangle aria-hidden />}>{error.message}</Alert>
            )}
            <PasswordInput
              label="Admin key"
              placeholder="nqk_..."
              leftSection={<IconKey size={16} aria-hidden />}
              value={key}
              onChange={(e) => setKey(e.currentTarget.value)}
              error={signIn.error?.message}
              autoFocus
              autoComplete="current-password"
            />
            <Button type="submit" loading={signIn.isPending} disabled={!key.trim()} fullWidth>
              Sign in
            </Button>
            <Text size="xs" c="dimmed">
              No key yet? On the dashboard machine run{" "}
              <Code>naqshkaar-dashboard create-key "your name" --scope admin</Code>. You stay signed in on
              this browser for 7 days.
            </Text>
          </Stack>
        </form>
      </Paper>
    </Center>
  );
}
