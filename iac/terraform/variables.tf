variable "resource_group_name" {
  description = "Resource group for all migration lab resources"
  type        = string
  default     = "rg-aks-migration"
}

variable "location" {
  description = "Azure region"
  type        = string
  default     = "southeastasia"
}

variable "cluster_name" {
  description = "AKS cluster name"
  type        = string
  default     = "aks-migration"
}

variable "kubernetes_version" {
  description = "Kubernetes version; null lets AKS pick the latest stable"
  type        = string
  default     = "1.33"
}

variable "vm_size" {
  description = "Node VM size — D2als_v7 is the cheapest x86 available in southeastasia (2 vCPU / 4 GB / AMD64)"
  type        = string
  default     = "Standard_D2als_v7"
}

variable "acr_name" {
  description = "ACR name — globally unique, alphanumeric only, 5-50 chars"
  type        = string
  default     = "acrmigrationlab"
}

variable "key_vault_name" {
  description = "Key Vault name — globally unique, 3-24 chars, alphanumeric and hyphens"
  type        = string
  default     = "thangesh-keyvault"
}

variable "tags" {
  description = "Tags applied to every resource"
  type        = map(string)
  default = {
    project     = "k8s-migration-ta"
    environment = "lab"
    managed_by  = "terraform"
  }
}
