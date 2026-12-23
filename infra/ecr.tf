resource "aws_ecr_repository" "app" {
  name                 = "order-voice"
  image_tag_mutability = "MUTABLE"
  force_delete         = true # destroy must not stop on pushed images

  image_scanning_configuration {
    scan_on_push = true
  }

  encryption_configuration {
    encryption_type = "AES256"
  }
}
