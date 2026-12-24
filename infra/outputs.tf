output "queue_url" {
  value = aws_sqs_queue.requests.url
}

output "bucket" {
  value = aws_s3_bucket.main.bucket
}

output "ecr_url" {
  value = aws_ecr_repository.app.repository_url
}

output "alb_dns" {
  value = aws_lb.api.dns_name
}
