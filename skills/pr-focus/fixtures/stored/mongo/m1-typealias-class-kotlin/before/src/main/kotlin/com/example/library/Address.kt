package com.example.library

import org.springframework.data.annotation.Id
import org.springframework.data.mongodb.core.mapping.Document

data class Address(val city: String, val zip: String)
