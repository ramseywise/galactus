resource "aws_cloudwatch_log_group" "service" {
  for_each          = toset(["worker", "api", "mlflow"])
  name              = "/order-voice/${each.key}"
  retention_in_days = 3
}

resource "aws_cloudwatch_metric_alarm" "dlq_not_empty" {
  alarm_name          = "order-voice-dlq-not-empty"
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateNumberOfMessagesVisible"
  dimensions          = { QueueName = aws_sqs_queue.dlq.name }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
}

# A warning only. It notifies nobody until an alarm action is added; it stops nothing.
resource "aws_cloudwatch_metric_alarm" "worker_at_max" {
  alarm_name          = "order-voice-worker-at-max"
  namespace           = "ECS/ContainerInsights"
  metric_name         = "RunningTaskCount"
  dimensions          = { ClusterName = aws_ecs_cluster.main.name, ServiceName = aws_ecs_service.worker.name }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 3 # 15 minutes
  threshold           = var.worker_max
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
}
