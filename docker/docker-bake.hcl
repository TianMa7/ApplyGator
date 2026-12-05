variable "IMAGE_NAME" {
  default = "ghcr.io/tianma7/applygator"
}

variable "TAG" {
  default = "latest"
}

variable "APP_VERSION" {
  default = "dev"
}

variable "VCS_REF" {
  default = "local"
}

variable "BUILD_DATE" {
  default = "unknown"
}

group "default" {
  targets = ["app"]
}

target "app" {
  context    = "."
  dockerfile = "docker/Dockerfile"
  target     = "runtime"
  platforms  = ["linux/amd64"]
  tags       = ["${IMAGE_NAME}:${TAG}"]
  args = {
    APP_VERSION = "${APP_VERSION}"
    VCS_REF     = "${VCS_REF}"
    BUILD_DATE  = "${BUILD_DATE}"
  }
}

target "local" {
  inherits = ["app"]
  tags     = ["applygator:local"]
  output   = ["type=docker"]
}
