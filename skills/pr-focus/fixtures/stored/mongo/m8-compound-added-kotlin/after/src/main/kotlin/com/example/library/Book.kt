package com.example.library

import org.springframework.data.annotation.Id
import org.springframework.data.annotation.Transient
import org.springframework.data.annotation.TypeAlias
import org.springframework.data.annotation.Version
import org.springframework.data.mongodb.core.index.CompoundIndex
import org.springframework.data.mongodb.core.index.CompoundIndexes
import org.springframework.data.mongodb.core.index.Indexed
import org.springframework.data.mongodb.core.mapping.Document
import org.springframework.data.mongodb.core.mapping.Field

@CompoundIndex(name = "isbn_branch", def = "{'isbn': 1, 'branch': 1}", unique = true)
@Document("books")
data class Book(
    @Id val id: String,
    val isbn: String,
    val branch: String,
)
