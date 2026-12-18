import { beforeEach, describe, expect, it, vi } from "vitest";

const { promptDialog } = vi.hoisted(() => ({ promptDialog: vi.fn() }));
vi.mock("../../../shared/ui/dialogs", () => ({ promptDialog }));

import { promptReviewFeedback } from "./reviewFeedback";

describe("promptReviewFeedback", () => {
  beforeEach(() => {
    promptDialog.mockReset();
  });

  it("reprompts whitespace-only feedback and never resolves empty", async () => {
    promptDialog
      .mockResolvedValueOnce("   \n\t ")
      .mockResolvedValueOnce("  请补复现日志  ");

    const result = await promptReviewFeedback();

    expect(result).toBe("请补复现日志");
    expect(promptDialog).toHaveBeenCalledTimes(2);
  });

  it("returns null when the human cancels", async () => {
    promptDialog.mockResolvedValueOnce(null);

    await expect(promptReviewFeedback()).resolves.toBeNull();
    expect(promptDialog).toHaveBeenCalledTimes(1);
  });
});
