import { useCallback, useEffect, useRef, useState } from "react";

export function useCanvasFullscreen() {
  const container = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const [fullscreen, setFullscreen] = useState(false);
  const close = useCallback(() => {
    setFullscreen(false);
    button.current?.focus();
  }, []);

  useEffect(() => {
    if (!fullscreen) return;
    function sync(event: Event) {
      if (
        event.target === container.current &&
        document.fullscreenElement !== container.current
      )
        close();
    }
    function escape(event: KeyboardEvent) {
      if (
        event.key === "Escape" &&
        !document.fullscreenElement &&
        !container.current?.querySelector("dialog[open]")
      ) {
        event.preventDefault();
        close();
      }
    }
    document.addEventListener("fullscreenchange", sync);
    document.addEventListener("keydown", escape, true);
    return () => {
      document.removeEventListener("fullscreenchange", sync);
      document.removeEventListener("keydown", escape, true);
    };
  }, [close, fullscreen]);

  async function toggle(onEnter?: () => void) {
    const element = container.current;
    if (!element) return;
    if (fullscreen) {
      if (document.fullscreenElement === element) {
        try {
          await document.exitFullscreen();
        } catch {
          if (document.fullscreenElement === element) return;
        }
      }
      close();
      return;
    }
    if (document.fullscreenEnabled && !document.fullscreenElement) {
      try {
        await element.requestFullscreen();
      } catch {
        // The web layout can still fill the viewport when native fullscreen is denied.
      }
    }
    if (element.isConnected) {
      onEnter?.();
      setFullscreen(true);
      button.current?.focus({ preventScroll: true });
    }
  }

  return { fullscreen, container, button, toggle };
}
