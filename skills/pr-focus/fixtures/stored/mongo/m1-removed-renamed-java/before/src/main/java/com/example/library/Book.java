package com.example.library;

import org.springframework.data.annotation.Id;
import org.springframework.data.annotation.Transient;
import org.springframework.data.annotation.TypeAlias;
import org.springframework.data.annotation.Version;
import org.springframework.data.mongodb.core.index.CompoundIndex;
import org.springframework.data.mongodb.core.index.CompoundIndexes;
import org.springframework.data.mongodb.core.index.Indexed;
import org.springframework.data.mongodb.core.mapping.Document;
import org.springframework.data.mongodb.core.mapping.Field;
import org.springframework.lang.NonNull;
import org.springframework.lang.Nullable;

@Document("books")
public class Book {
    @Id private String id;
    private String isbn;
    @Nullable private String shelf;
    private String title;
    private static final String KIND = "x";
    @Transient private String cache;
}
