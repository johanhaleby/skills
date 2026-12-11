package com.example.library

import org.springframework.data.annotation.Id
import org.springframework.data.mongodb.core.mapping.Document

@Document("books")
data class Book(
    @Id val id: String,
    val tags: List<String?>,
    val scores: Map<String, Int?>,
)
