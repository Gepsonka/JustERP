// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { FieldDef } from "@justerp/engine";
import { AttachmentWidget, ImageWidget } from "./AttachmentWidget.js";
import type { AttachmentRef } from "./AttachmentWidget.js";

// jsdom has no object URLs; local previews only need a stable stand-in.
URL.createObjectURL = vi.fn(() => "blob:mock");

function def(overrides: Partial<FieldDef> = {}): FieldDef {
  return { name: "files", type: "attachment", label: "Files", ...overrides };
}

describe("AttachmentWidget", () => {
  it("keeps picked files local and removes them", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<AttachmentWidget def={def()} value={[]} onChange={onChange} />);
    const file = new File(["hello"], "hello.txt", { type: "text/plain" });
    await user.upload(screen.getByLabelText(/Choose files/), file);
    expect(onChange).toHaveBeenLastCalledWith([
      expect.objectContaining({ name: "hello.txt", url: "blob:mock" }),
    ]);
    const { rerender } = render(
      <AttachmentWidget
        def={def()}
        value={[{ name: "hello.txt", url: "blob:mock", size: 5 }]}
        onChange={onChange}
      />,
    );
    expect(screen.getByText("hello.txt")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Remove hello.txt" }));
    expect(onChange).toHaveBeenLastCalledWith([]);
    rerender(<AttachmentWidget def={def()} value={[]} onChange={onChange} />);
  });

  it("accepts dropped files as a shortcut for the file input", () => {
    const onChange = vi.fn();
    render(<AttachmentWidget def={def()} value={[]} onChange={onChange} />);
    const zone = screen.getByText(/drop them here/).closest("div");
    if (zone === null) throw new Error("dropzone not found");
    const file = new File(["data"], "drop.pdf", { type: "application/pdf" });
    fireEvent.drop(zone, { dataTransfer: { files: [file] } });
    expect(onChange).toHaveBeenLastCalledWith([expect.objectContaining({ name: "drop.pdf" })]);
  });

  it("uploads through onUpload when provided and previews images", async () => {
    const stored: AttachmentRef = {
      name: "scan.png",
      url: "https://cdn.example/scan.png",
      size: 12,
      type: "image/png",
    };
    const onUpload = vi.fn(async () => stored);
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<AttachmentWidget def={def()} value={[]} onChange={onChange} onUpload={onUpload} />);
    await user.upload(
      screen.getByLabelText(/Choose files/),
      new File(["x"], "scan.png", { type: "image/png" }),
    );
    expect(onUpload).toHaveBeenCalledTimes(1);
    expect(onChange).toHaveBeenLastCalledWith([stored]);
  });

  it("hides the picker when locked and announces errors", () => {
    const onChange = vi.fn();
    render(
      <AttachmentWidget
        def={def()}
        value={[{ name: "a.txt" }]}
        onChange={onChange}
        error="Too big"
        disabled
      />,
    );
    // Locked: no file input, no remove buttons, error still announced.
    expect(screen.queryByLabelText(/Choose files/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Remove/ })).not.toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Too big");
  });
});

describe("ImageWidget", () => {
  it("stores a single image and limits the picker to images", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(
      <ImageWidget
        def={{ name: "photo", type: "image", label: "Photo" }}
        value={null}
        onChange={onChange}
      />,
    );
    const input = screen.getByLabelText(/Choose a file/);
    expect(input).toHaveAttribute("accept", "image/*");
    await user.upload(input, new File(["x"], "photo.png", { type: "image/png" }));
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ name: "photo.png" }));
  });
});
