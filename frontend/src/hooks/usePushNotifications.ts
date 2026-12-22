/**
 * React Query and state hooks for web push on this device: the server's push configuration, whether
 * this device is subscribed, and the enable and disable actions.
 */

import { useMutation, useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { ApiError, api } from "../lib/api";
import {
  enableDevicePush,
  getPushSupport,
  PushPermissionDeniedError,
  type PushSupport,
  removeThisDevice,
  thisDeviceIsOn,
} from "../lib/push";
import type { PushConfig } from "../types";

/** Query key for the server's push configuration. */
const PUSH_CONFIG_KEY = ["push-config"] as const;

/**
 * Reads whether push is on for this device: a local subscription that the server confirms is this
 * learner's own. A device that belongs to someone else, or to nobody, reads as off.
 *
 * @returns True when push is on for the signed-in learner on this device.
 */
function readSubscribed(): Promise<boolean> {
  return thisDeviceIsOn((endpoint) => api.push.isOwnDevice(endpoint));
}

/**
 * Sorts a failed enable or disable into the categories the copy explains.
 *
 * @param failure - The error the mutation threw, or null when nothing failed.
 * @returns "denied" for a refused permission, "limited" when Engage asked to wait, else "failed".
 */
export function devicePushError(failure: Error | null): DevicePush["error"] {
  if (!failure) return null;
  if (failure instanceof PushPermissionDeniedError) return "denied";
  return failure instanceof ApiError && failure.status === 429 ? "limited" : "failed";
}

/** What the device-push controls show. */
export interface DevicePush {
  /** Whether this browser can do push, and what the learner must do first on iOS. */
  support: PushSupport;
  /** Whether the server can send pushes at all (VAPID is configured). */
  serverEnabled: boolean;
  /** True when this device is subscribed; undefined while the subscription is being read. */
  subscribed: boolean | undefined;
  /** True while an enable or disable request is in flight. */
  pending: boolean;
  /** The last failure, in plain categories the copy can explain. */
  error: "denied" | "limited" | "failed" | null;
  /** Asks for permission and subscribes this device. */
  enable: () => void;
  /** Unsubscribes this device on the server and in the browser. */
  disable: () => void;
}

/**
 * The server's push configuration: whether push is set up and the public key to subscribe with.
 *
 * @returns Query for GET /api/v1/me/push-subscriptions/.
 */
export function usePushConfig() {
  return useQuery<PushConfig>({
    queryKey: PUSH_CONFIG_KEY,
    queryFn: () => api.push.config(),
    staleTime: 1000 * 60 * 5,
  });
}

/**
 * Push state for this device, with enable and disable.
 *
 * @returns The support level, subscription state, pending flag, error category and actions.
 */
export function useDevicePush(): DevicePush {
  const config = usePushConfig();
  const [support] = useState<PushSupport>(() => getPushSupport());
  const [subscribed, setSubscribed] = useState<boolean | undefined>(undefined);
  const publicKey = config.data?.enabled ? config.data.public_key : null;

  useEffect(() => {
    if (support !== "supported") {
      return;
    }
    let active = true;
    readSubscribed().then((on) => {
      if (active) setSubscribed(on);
    });
    return () => {
      active = false;
    };
  }, [support]);

  const enable = useMutation({
    mutationFn: async () => {
      if (!publicKey) {
        throw new Error("Push is not set up on this server.");
      }
      await api.push.subscribe(await enableDevicePush(publicKey));
    },
    onSuccess: () => setSubscribed(true),
  });

  const disable = useMutation({
    mutationFn: () => removeThisDevice((endpoint) => api.push.unsubscribe(endpoint)),
    // Re-read after success or failure: the browser is unsubscribed even when the server call fails.
    onSettled: () => {
      void readSubscribed().then(setSubscribed);
    },
  });

  return {
    support,
    serverEnabled: config.data?.enabled === true,
    subscribed,
    pending: enable.isPending || disable.isPending,
    error: devicePushError(enable.error ?? disable.error),
    enable: () => {
      enable.reset();
      disable.reset();
      enable.mutate();
    },
    disable: () => {
      enable.reset();
      disable.reset();
      disable.mutate();
    },
  };
}
