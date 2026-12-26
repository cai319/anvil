import { callOperation } from "../../../shared/api/generatedClient";
import type { Schemas } from "../../../shared/api/http";

export type QualityReview = Schemas["QualityReview"];
export type QualityReviewList = Schemas["QualityReviewList"];
export type ReviewStatus = QualityReview["status"];
export type ReviewMode = QualityReview["mode"];

export const qualityReviewsApi = {
  listQualityReviews: (taskId: string, signal?: AbortSignal) =>
    callOperation("list_quality_reviews_api_v1_tasks__tid__quality_reviews_get", {
      path: { tid: taskId }, signal,
    }),
  createQualityReview: (taskId: string, body: Schemas["ReviewRequest"]) =>
    callOperation("create_quality_review_api_v1_tasks__tid__quality_reviews_post", {
      path: { tid: taskId }, body,
    }),
  actOnQualityReview: (taskId: string, id: string, body: Schemas["ReviewAction"]) =>
    callOperation("act_on_quality_review_api_v1_tasks__tid__quality_reviews__rid__actions_post", {
      path: { tid: taskId, rid: id }, body,
    }),
};
