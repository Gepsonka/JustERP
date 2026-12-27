import { Toaster as SonnerToaster, type ToasterProps } from "sonner";

interface LabelledToasterProps extends ToasterProps {
  /** Names the close button of messages that have one. */
  closeLabel?: string;
}

function Toaster({ closeLabel, ...props }: LabelledToasterProps): React.JSX.Element {
  return (
    <SonnerToaster
      className="toaster group"
      toastOptions={{
        ...(closeLabel === undefined ? {} : { closeButtonAriaLabel: closeLabel }),
        classNames: {
          toast:
            "group toast group-[.toaster]:bg-background group-[.toaster]:text-foreground group-[.toaster]:border-border group-[.toaster]:shadow-lg",
          description: "group-[.toast]:text-muted-foreground",
          actionButton: "group-[.toast]:bg-primary group-[.toast]:text-primary-foreground",
          cancelButton: "group-[.toast]:bg-muted group-[.toast]:text-muted-foreground",
        },
      }}
      {...props}
    />
  );
}

export { Toaster };
export { toast } from "sonner";
